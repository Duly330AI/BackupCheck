"""Windows-Pfadprüfung, Verzeichniserfassung und SHA-256 für BackupCheck."""

import ctypes
import hashlib
import os
import re
import stat
from collections.abc import Callable, Iterable, Iterator
from ctypes import wintypes
from dataclasses import dataclass, field
from functools import cmp_to_key
from heapq import merge
from itertools import groupby
from os import fstat, scandir
from pathlib import Path
from threading import Event

from .models import ComparisonProgress, EntryResult, EntryType, ProgressPhase, ResultKind, RunReport, RunStatus


_BLOCK_SIZE = 1024 * 1024
_FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
_DRIVE_REMOVABLE, _DRIVE_FIXED, _DRIVE_REMOTE = 2, 3, 4
_EXTENDED_PREFIX = "\\\\?\\"
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_DRIVE_LETTER = re.compile(r"[A-Za-z]:")
_VOLUME_NAME = re.compile(
    r"Volume\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}", re.ASCII | re.IGNORECASE
)
_DISK_DEVICE = re.compile(
    r"\\Device\\Harddisk(?:Volume[0-9]+|[0-9]+\\Partition[0-9]+)", re.ASCII | re.IGNORECASE
)


class FileCheckError(Exception):
    """Die Datei konnte nicht zuverlässig gehasht werden."""


class _DirectoryCheckError(FileCheckError):
    def __init__(self, path: Path, detail: str) -> None:
        super().__init__(detail)
        self.path = path


class RootValidationError(ValueError):
    """Eine Prüfwurzel ist nicht sicher oder überlappt mit der anderen."""


class CheckAborted(Exception):
    """Signal für einen kooperativen Abbruch."""


class HashAborted(CheckAborted):
    """Der laufende Hash wurde auf Nutzerwunsch verworfen."""


@dataclass(frozen=True)
class _FileHash:
    size: int
    sha256: str


class _FindData(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME),
        ("ftLastWriteTime", wintypes.FILETIME),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("dwReserved0", wintypes.DWORD),
        ("dwReserved1", wintypes.DWORD),
        ("cFileName", wintypes.WCHAR * 260),
        ("cAlternateFileName", wintypes.WCHAR * 14),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_compare_string_ordinal = _kernel32.CompareStringOrdinal
_compare_string_ordinal.argtypes = (
    wintypes.LPCWSTR, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int, wintypes.BOOL,
)
_compare_string_ordinal.restype = ctypes.c_int
_query_dos_device = _kernel32.QueryDosDeviceW
_query_dos_device.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
_query_dos_device.restype = wintypes.DWORD
_get_drive_type = _kernel32.GetDriveTypeW
_get_drive_type.argtypes = (wintypes.LPCWSTR,)
_get_drive_type.restype = wintypes.UINT
_find_first_file = _kernel32.FindFirstFileW
_find_first_file.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(_FindData))
_find_first_file.restype = wintypes.HANDLE
_find_close = _kernel32.FindClose
_find_close.argtypes = (wintypes.HANDLE,)
_find_close.restype = wintypes.BOOL


def _compare_names(left: str, right: str, *, ignore_case: bool = True) -> int:
    result = _compare_string_ordinal(left, -1, right, -1, ignore_case)
    if result == 0:
        raise ctypes.WinError(ctypes.get_last_error())
    return result - 2


_name_key = cmp_to_key(_compare_names)


def _device_target(drive: str) -> str:
    size = 512
    while True:
        buffer = ctypes.create_unicode_buffer(size)
        if _query_dos_device(drive, buffer, size):
            return buffer.value  # Der erste Eintrag ist die aktive Zuordnung.
        error = ctypes.get_last_error()
        if error != 122 or size == 32768:  # ERROR_INSUFFICIENT_BUFFER
            raise ctypes.WinError(error)
        size *= 2


def _local_path(path: str | os.PathLike[str]) -> Path:
    """Prüfe die Laufwerkszuordnung, bevor ein Prüfpfad berührt wird."""
    raw = os.fspath(path).replace("/", "\\")
    seen_drives: set[str] = set()
    while True:
        selected = Path(raw)
        drive = selected.drive.removeprefix(_EXTENDED_PREFIX)
        if not selected.is_absolute() or not (
            _DRIVE_LETTER.fullmatch(drive) or _VOLUME_NAME.fullmatch(drive)
        ):
            raise RootValidationError("Nur absolute lokale Laufwerkspfade sind zulässig (kein UNC-/Netzwerkpfad).")
        if ".." in selected.parts[1:]:
            if raw.startswith(_EXTENDED_PREFIX):
                raise RootValidationError("Ein erweiterter Windows-Pfad darf keine '..'-Komponente enthalten.")
            selected = Path(os.path.normpath(raw))
        parts = selected.parts[1:]
        if any(os.path.isreserved(part) for part in parts):
            raise RootValidationError("Der Pfad enthält einen reservierten Windows-Dateinamen.")
        if drive.lower() in seen_drives:
            raise RootValidationError("Zyklische Laufwerkszuordnung.")
        seen_drives.add(drive.lower())
        target = _device_target(drive)
        if target.startswith("\\??\\"):
            # SUBST über die DOS-Gerätezuordnung auflösen, ohne den Alias zu betreten.
            raw = str(Path(target[4:]).joinpath(*parts))
            continue
        if not _DISK_DEVICE.fullmatch(target):
            raise RootValidationError(
                f"{drive} ist ein Netzlaufwerk oder keinem nachweisbar lokalen Datenträger zugeordnet."
            )
        anchor = _EXTENDED_PREFIX + drive + "\\"
        drive_type = _get_drive_type(anchor)
        if drive_type == _DRIVE_REMOTE:
            raise RootValidationError(f"{drive} ist ein Netzlaufwerk.")
        if drive_type not in (_DRIVE_FIXED, _DRIVE_REMOVABLE):
            raise RootValidationError(f"{drive} ist kein bestätigter lokaler Datenträger (Laufwerkstyp {drive_type}).")
        return Path(anchor).joinpath(*parts)


def _find_attributes(path: Path) -> int:
    """Gezielte Verzeichnisabfrage für den Namen, auch für RECALL_ON_OPEN."""
    data = _FindData()
    handle = _find_first_file(str(path), ctypes.byref(data))
    if handle == _INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    if not _find_close(handle):
        raise ctypes.WinError(ctypes.get_last_error())
    return data.dwFileAttributes


def _check_cancel(cancel: Event | None, error_type: type[CheckAborted] = CheckAborted) -> None:
    if cancel is not None and cancel.is_set():
        raise error_type("Prüfung abgebrochen.")


def _unsafe_attributes(attributes: int | None, *, from_listing: bool) -> str:
    if not attributes:
        return "Windows-Dateiattribute konnten nicht sicher ermittelt werden."
    if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "Nicht unterstützter Reparse Point oder symbolischer Link."
    if attributes & stat.FILE_ATTRIBUTE_OFFLINE:
        return "Der Eintrag ist als offline gekennzeichnet."
    recall = _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    if from_listing:
        # Das ON_OPEN-Bit kann außerhalb der Auflistung EA bedeuten.
        recall |= _FILE_ATTRIBUTE_RECALL_ON_OPEN
    if attributes & recall:
        return "Der Eintrag hat ein Recall-Attribut und könnte Daten nachladen."
    return ""


def _check_stat(info: os.stat_result) -> None:
    reason = _unsafe_attributes(info.st_file_attributes, from_listing=False)
    if reason:
        raise FileCheckError(reason)
    if stat.S_ISLNK(info.st_mode):
        raise FileCheckError("Nicht unterstützter symbolischer Link.")


def _fresh_info(path: Path) -> os.stat_result:
    if path.name:  # Eine vorgeprüfte Volume-Wurzel hat keinen Elternordner.
        reason = _unsafe_attributes(_find_attributes(path), from_listing=True)
        if reason:
            raise FileCheckError(reason)
    # lstat kann bei Nicht-Namenssurrogaten unter Windows dem Reparse Point folgen.
    # Deshalb erst nach der gezielten Verzeichnisabfrage einsetzen.
    info = os.lstat(path)
    _check_stat(info)
    return info


_DirectoryIds = tuple[tuple[int, int], ...]


def _directory_identities(path: Path, cancel: Event | None = None, expected: _DirectoryIds = ()) -> _DirectoryIds:
    """Lies die Verzeichnisidentitäten eines vorgeprüften lokalen Pfads."""
    identities = []
    for index, directory in enumerate((*reversed(path.parents), path)):
        _check_cancel(cancel)
        try:
            info = _fresh_info(directory)
        except (OSError, FileCheckError) as error:
            raise _DirectoryCheckError(directory, str(error)) from error
        if not stat.S_ISDIR(info.st_mode):
            raise _DirectoryCheckError(directory, f"Kein reguläres Verzeichnis ({directory}).")
        # Nur die erste Komponente ist die bestätigte Volume-Wurzel.
        # Hat sie auf FAT die Datei-ID 0, muss die Geräte-ID verfügbar sein.
        identity = info.st_dev, info.st_ino
        if info.st_ino == 0 and (index != 0 or info.st_dev == 0):
            raise _DirectoryCheckError(directory, "Die Verzeichnisidentität konnte nicht sicher bestätigt werden.")
        if index < len(expected) and identity != expected[index]:
            raise _DirectoryCheckError(directory, "Die Verzeichnisidentität hat sich erkennbar geändert.")
        identities.append(identity)
    return tuple(identities)


def _root_info(path: str | os.PathLike[str]) -> tuple[Path, _DirectoryIds]:
    try:
        local = _local_path(path)
        identities = _directory_identities(local)
        canonical = _local_path(os.path.realpath(local, strict=True))
        canonical_ids = _directory_identities(canonical)
        if identities != canonical_ids:
            raise RootValidationError("Die Verzeichnisidentität konnte nicht sicher bestätigt werden.")
    except (OSError, RootValidationError, FileCheckError) as error:
        raise RootValidationError(f"Unzulässige Prüfwurzel {path}: {error}") from error
    return canonical, canonical_ids


def validate_roots(source: str | os.PathLike[str], backup: str | os.PathLike[str]) -> tuple[Path, Path]:
    """Validiere zwei Wurzeln und lehne Gleichheit oder Verschachtelung ab."""
    source_path, source_ids = _root_info(source)
    backup_path, backup_ids = _root_info(backup)
    if source_ids[-1] in backup_ids or backup_ids[-1] in source_ids:
        raise RootValidationError("Quelle und Backup sind identisch oder ineinander verschachtelt.")
    return source_path, backup_path


def _require_regular_file(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise FileCheckError("Der Eintrag ist keine reguläre Datei.")


def _file_state(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_birthtime_ns


def _local_check_path(path: Path, *, already_validated: bool) -> Path:
    try:
        local = _local_path(path)
    except (OSError, RootValidationError) as error:
        raise _DirectoryCheckError(Path(path.anchor), str(error)) from error
    if already_validated and local.parts != path.parts:
        raise _DirectoryCheckError(Path(path.anchor), "Die Laufwerkszuordnung hat sich erkennbar geändert.")
    return local


def _hash_local_file(
    path: Path, cancel: Event | None = None, *, directory_ids: _DirectoryIds = (),
) -> _FileHash:
    """Hashe einen Kandidaten aus der Erfassung mit frischen Dateimetadaten."""
    _check_cancel(cancel, HashAborted)
    digest = hashlib.sha256()
    bytes_read = 0
    changed = "Datei hat sich bei der Prüfung erkennbar geändert."
    try:
        path = _local_check_path(path, already_validated=bool(directory_ids))
        parent_ids = _directory_identities(path.parent, cancel, directory_ids)
        before = _fresh_info(path)
        _require_regular_file(before)
        expected_state = _file_state(before)
        _check_cancel(cancel, HashAborted)

        with open(path, "rb", buffering=0) as stream:
            opened = fstat(stream.fileno())
            _check_stat(opened)
            _require_regular_file(opened)
            if _file_state(opened) != expected_state:
                raise FileCheckError(changed)

            while True:
                _check_cancel(cancel, HashAborted)
                block = stream.read(_BLOCK_SIZE)
                if not block:
                    break
                bytes_read += len(block)
                if bytes_read > before.st_size:
                    raise FileCheckError(changed)
                digest.update(block)

            _check_cancel(cancel, HashAborted)
            after_read = fstat(stream.fileno())
            _check_stat(after_read)
            _require_regular_file(after_read)
            if bytes_read != before.st_size or _file_state(after_read) != expected_state:
                raise FileCheckError(changed)

        _local_check_path(path, already_validated=True)
        _directory_identities(path.parent, cancel, parent_ids)
        after = _fresh_info(path)
        _require_regular_file(after)
        if _file_state(after) != expected_state:
            raise FileCheckError(changed)
    except HashAborted:
        raise
    except CheckAborted as error:
        raise HashAborted(str(error)) from error
    except FileNotFoundError as error:
        raise FileCheckError(f"Datei oder Pfad wurde nicht gefunden ({error}).") from error
    except PermissionError as error:
        raise FileCheckError(f"Zugriff auf die Datei oder ihre Metadaten verweigert ({error}).") from error
    except OSError as error:
        raise FileCheckError(f"Datei oder Metadaten konnten nicht gelesen werden ({error}).") from error

    _check_cancel(cancel, HashAborted)
    return _FileHash(bytes_read, digest.hexdigest())


@dataclass
class _ScannedEntry:
    path: Path
    entry_type: EntryType
    detail: str = ""
    children: list["_ScannedEntry"] = field(default_factory=list)
    directory_ids: _DirectoryIds = ()


@dataclass(frozen=True)
class _FilePair:
    relative_path: str
    source: Path | None
    backup: Path | None
    source_directory: _ScannedEntry
    backup_directory: _ScannedEntry
    source_error: str = ""
    backup_error: str = ""


def _scan_entry(entry: os.DirEntry[str]) -> _ScannedEntry:
    path = Path(entry.path)
    try:
        # Auf Windows kommen diese Attribute aus der laufenden Auflistung.
        info = entry.stat(follow_symlinks=False)
    except OSError as error:
        return _ScannedEntry(path, EntryType.SPECIAL, f"Eintrag konnte nicht sicher erfasst werden ({error}).")
    attributes = getattr(info, "st_file_attributes", None) or 0
    reason = _unsafe_attributes(attributes, from_listing=True)
    if not reason and os.path.isreserved(entry.name):
        reason = "Reservierter Windows-Dateiname."
    if attributes & stat.FILE_ATTRIBUTE_DIRECTORY or stat.S_ISDIR(info.st_mode):
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or stat.S_ISLNK(info.st_mode):
            return _ScannedEntry(path, EntryType.LINK, reason or "Nicht unterstützter Verzeichnis-Link.")
        return _ScannedEntry(path, EntryType.DIRECTORY, reason)
    if stat.S_ISREG(info.st_mode):
        return _ScannedEntry(path, EntryType.FILE, reason)
    if attributes and (stat.S_IFMT(info.st_mode) or reason):
        return _ScannedEntry(path, EntryType.FILE, reason or "Nicht unterstützter dateiartiger Eintrag.")
    # Ohne belastbare Typinformation kann der Pfad ein unbekannter Unterbaum sein.
    return _ScannedEntry(path, EntryType.SPECIAL, reason or "Eintragstyp konnte nicht sicher festgestellt werden.")


def _entry_key(entry: _ScannedEntry):
    return _name_key(entry.path.name)


def _sorted_children(children: list[_ScannedEntry]) -> list[_ScannedEntry]:
    children.sort(key=_entry_key)
    unique = []
    for _, group in groupby(children, key=_entry_key):
        entries = list(group)
        if len(entries) == 1:
            unique.append(entries[0])
        else:
            entries.sort(key=lambda entry: entry.path.name)
            names = ", ".join(repr(entry.path.name) for entry in entries)
            unique.append(_ScannedEntry(
                entries[0].path, EntryType.CONFLICT, f"Windows-Namenskollision zwischen {names}.",
            ))
    return unique


def _scan_tree(root: Path, cancel: Event | None = None) -> _ScannedEntry:
    """Erfasse eine geprüfte Wurzel. Ein fehlerhafter Ordner liefert keine Teilmenge."""
    _check_cancel(cancel)
    tree = _ScannedEntry(root, EntryType.DIRECTORY)
    pending: list[tuple[_ScannedEntry, tuple[_ScannedEntry, ...]]] = [(tree, ())]
    while pending:
        _check_cancel(cancel)
        directory, parents = pending.pop()
        if any(parent.detail for parent in parents):
            continue
        try:
            path = _local_check_path(directory.path, already_validated=True)
            known_ids = parents[-1].directory_ids if parents else ()
            before = _directory_identities(path, cancel, known_ids)
            with scandir(path) as entries:
                children = []
                for entry in entries:
                    _check_cancel(cancel)
                    children.append(_scan_entry(entry))
            _check_cancel(cancel)
            _local_check_path(path, already_validated=True)
            _directory_identities(path, cancel, before)
        except (OSError, FileCheckError) as error:
            blocked = directory
            if isinstance(error, _DirectoryCheckError) and error.path != directory.path:
                blocked = next((parent for parent in parents if parent.path == error.path), tree)
            blocked.detail = f"Verzeichnis konnte nicht vollständig erfasst werden ({error})."
            blocked.children.clear()
            continue
        directory.directory_ids = before
        directory.children = _sorted_children(children)
        child_parents = (*parents, directory)
        pending.extend(
            (entry, child_parents) for entry in reversed(directory.children)
            if entry.entry_type is EntryType.DIRECTORY and not entry.detail
        )
    _check_cancel(cancel)
    return tree


def _paired_children(
    source: _ScannedEntry | None, backup: _ScannedEntry | None,
) -> Iterator[tuple[_ScannedEntry | None, _ScannedEntry | None]]:
    source_entries = ((True, entry) for entry in source.children) if source else ()
    backup_entries = ((False, entry) for entry in backup.children) if backup else ()

    def key(item):
        return _entry_key(item[1])

    for _, entries in groupby(merge(source_entries, backup_entries, key=key), key=key):
        left = right = None
        for from_source, entry in entries:
            if from_source:
                left = entry
            else:
                right = entry
        yield left, right


def _match_trees(
    source: _ScannedEntry, backup: _ScannedEntry, cancel: Event | None = None,
) -> Iterator[_FilePair | EntryResult]:
    """Ordne fertige Erfassungen zu und schließe belegte Fehlerbereiche aus."""
    pending: list[tuple[_ScannedEntry | None, _ScannedEntry | None, _ScannedEntry, _ScannedEntry]] = [
        (source, backup, source, backup),
    ]
    while pending:
        _check_cancel(cancel)
        left, right, source_directory, backup_directory = pending.pop()
        left_name = left.path.relative_to(source.path).as_posix() if left else None
        right_name = right.path.relative_to(backup.path).as_posix() if right else None
        relative_path = left_name if left is not None else right_name
        assert relative_path is not None

        entries = [entry for entry in (left, right) if entry is not None]
        kinds = {entry.entry_type for entry in entries}
        errors = [entry for entry in entries if entry.detail]
        details = []
        if EntryType.FILE in kinds and kinds & {EntryType.DIRECTORY, EntryType.LINK}:
            error_type = EntryType.CONFLICT
            details.append(f"Datei-Ordner-Konflikt zwischen Quelle ({left_name}) und Backup ({right_name}).")
        elif errors and (len(errors) == len(entries) or kinds != {EntryType.FILE}):
            error_type = next(
                (entry.entry_type for entry in errors if entry.entry_type is not EntryType.FILE),
                EntryType.FILE,
            )
        elif EntryType.DIRECTORY in kinds:
            pending.extend(
                (left_child, right_child, left or source_directory, right or backup_directory)
                for left_child, right_child in reversed(list(_paired_children(left, right)))
            )
            continue
        else:
            yield _FilePair(
                relative_path, left.path if left else None, right.path if right else None,
                source_directory, backup_directory,
                left.detail if left else "", right.detail if right else "",
            )
            continue

        for side, name, entry in (("Quelle", left_name, left), ("Backup", right_name, right)):
            if entry is not None and entry.detail:
                details.append(f"{side} ({name}) – {entry.detail}")
        if left_name and right_name and left_name != right_name:
            details.append(f"Schreibweisen in Quelle ({left_name}) und Backup ({right_name}).")
        yield EntryResult(relative_path, error_type, ResultKind.CHECK_ERROR, detail=" ".join(details))


def _compare_file_pair(
    pair: _FilePair, source_root: Path, backup_root: Path, cancel: Event | None,
) -> EntryResult:
    sides = (
        ("Quelle", pair.source, pair.source_directory, source_root, pair.source_error),
        ("Backup", pair.backup, pair.backup_directory, backup_root, pair.backup_error),
    )
    if pair.source is None:
        sides = sides[::-1]  # Die nicht vorhandene Seite nach dem Hashen erneut absichern.
    hashes: dict[str, _FileHash] = {}
    details = []
    for side, path, directory, root, scan_error in sides:
        try:
            if scan_error:
                details.append(f"{side} – {scan_error}")
            elif path is not None:
                try:
                    hashes[side] = _hash_local_file(path, cancel, directory_ids=directory.directory_ids)
                except _DirectoryCheckError:
                    raise
                except FileCheckError as error:
                    details.append(f"{side} – {error}")
                else:
                    continue
            # Auch nach einem Lesefehler kann sich die Ursache als Strukturfehler erweisen.
            _local_check_path(directory.path, already_validated=True)
            _directory_identities(directory.path, cancel, directory.directory_ids)
        except _DirectoryCheckError as error:
            location = error.path.relative_to(root) if error.path.is_relative_to(root) else Path(".")
            depth = len(location.parts)
            source_parts = pair.source_directory.path.relative_to(source_root).parts
            parts = source_parts if depth <= len(source_parts) else pair.relative_path.split("/")
            area = "/".join(parts[:depth]) or "."
            return EntryResult(
                area, EntryType.DIRECTORY, ResultKind.CHECK_ERROR,
                detail=f"{side} ({location.as_posix()}) – {error}",
            )
    _check_cancel(cancel)

    source_hash = hashes.get("Quelle")
    backup_hash = hashes.get("Backup")
    if details:
        result = ResultKind.CHECK_ERROR
    elif source_hash is None:
        result = ResultKind.ONLY_IN_BACKUP
    elif backup_hash is None:
        result = ResultKind.MISSING_IN_BACKUP
    elif source_hash.sha256 == backup_hash.sha256:
        result = ResultKind.IDENTICAL
    else:
        result = ResultKind.DIFFERENT_CONTENT

    if pair.source is not None and pair.backup is not None:
        backup_name = pair.backup.relative_to(backup_root).as_posix()
        if backup_name != pair.relative_path:
            details.append(f"Schreibweisen in Quelle ({pair.relative_path}) und Backup ({backup_name}).")
    return EntryResult(
        pair.relative_path, EntryType.FILE, result,
        source_size=source_hash.size if source_hash is not None else None,
        backup_size=backup_hash.size if backup_hash is not None else None,
        source_sha256=source_hash.sha256 if source_hash is not None else None,
        backup_sha256=backup_hash.sha256 if backup_hash is not None else None,
        detail=" ".join(details),
    )


def _in_area(relative_path: str, area: str) -> bool:
    if area == "." or relative_path == area or relative_path.startswith(area + "/"):
        return True
    components = relative_path.split("/")
    area_components = area.split("/")
    return len(area_components) <= len(components) and all(
        _compare_names(a, b) == 0 for a, b in zip(area_components, components)
    )


def compare_directories(
    source: str | os.PathLike[str], backup: str | os.PathLike[str], *, cancel: Event | None = None,
    progress: Callable[[ComparisonProgress], None] | None = None,
) -> RunReport:
    """Vergleiche zwei lokale Windows-Verzeichnisse.

    Ungültige Wurzeln lösen vor dem Lauf RootValidationError aus. Ein gesetztes
    Abbruchsignal beendet einen gestarteten Lauf an der nächsten Prüfstelle.
    progress läuft synchron im aufrufenden Thread und meldet Bearbeitungsschritte.
    Kategorien, Prüffehler und Laufstatus stehen im zurückgegebenen RunReport.
    """
    source_root, backup_root = validate_roots(source, backup)
    entries: list[EntryResult] = []
    blocked: list[str] = []
    try:
        _check_cancel(cancel)
        if progress is not None:
            progress(ComparisonProgress(ProgressPhase.SCANNING))
        source_tree = _scan_tree(source_root, cancel)
        backup_tree = _scan_tree(backup_root, cancel)
        items: Iterable[_FilePair | EntryResult] = _match_trees(source_tree, backup_tree, cancel)
        total_steps = None
        if progress is not None:
            planned = list(items)
            items = planned
            total_steps = len(planned)
            _check_cancel(cancel)
            progress(ComparisonProgress(ProgressPhase.COMPARING, 0, total_steps))

        for completed_steps, item in enumerate(items, 1):
            _check_cancel(cancel)
            if not any(_in_area(item.relative_path, area) for area in blocked):
                if isinstance(item, EntryResult):
                    entry = item
                else:
                    entry = _compare_file_pair(item, source_root, backup_root, cancel)
                    if entry.entry_type is EntryType.DIRECTORY:
                        # Ein später unsicher gewordener Ordner entwertet auch frühere Teilzeilen.
                        area = entry.relative_path
                        entries = [prior for prior in entries if not _in_area(prior.relative_path, area)]
                        blocked = [prior for prior in blocked if not _in_area(prior, area)]
                        blocked.append(area)
                entries.append(entry)
            if progress is not None:
                progress(ComparisonProgress(ProgressPhase.COMPARING, completed_steps, total_steps))
        _check_cancel(cancel)
    except CheckAborted as error:
        return RunReport(RunStatus.ABORTED, tuple(entries), detail=str(error))
    except Exception as error:
        return RunReport(RunStatus.FAILED, tuple(entries), detail=f"{type(error).__name__} – {error}")

    status = RunStatus.COMPLETED_WITH_ERRORS if any(
        entry.result is ResultKind.CHECK_ERROR for entry in entries
    ) else RunStatus.COMPLETED
    return RunReport(status, tuple(entries))
