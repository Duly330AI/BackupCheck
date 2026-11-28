"""CSV-Prüfberichte gemäß der abgenommenen Spezifikation für Windows 11."""

import csv
import ctypes
import os
import re
import stat
from contextlib import ExitStack
from ctypes import wintypes
from dataclasses import dataclass
from functools import cmp_to_key, partial
from pathlib import Path
from tempfile import NamedTemporaryFile

from .compare import (
    FileCheckError, RootValidationError, _compare_names, _DirectoryIds, _file_state,
    _fresh_info, _INVALID_HANDLE_VALUE, _kernel32, _local_path, _root_info,
)
from .models import EntryResult, EntryType, ResultKind, RunReport, RunStatus


_HEADER = (
    "record_type", "run_status", "report_complete", "relative_path", "entry_type", "result",
    "source_size", "backup_size", "source_sha256", "backup_sha256", "detail",
)
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_DETAIL_PREFIXES = ("Fehler: ", "Hinweis: ")
_component_key = cmp_to_key(_compare_names)
_spelling_key = cmp_to_key(partial(_compare_names, ignore_case=False))
_PathInput = str | os.PathLike[str]

_FILE_LIST_DIRECTORY = 0x0001
_FILE_SHARE_READ = 0x0001
_FILE_SHARE_WRITE = 0x0002
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_VOLUME_NAME_GUID = 0x0001
_create_file = _kernel32.CreateFileW
_create_file.argtypes = (
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
)
_create_file.restype = wintypes.HANDLE
_close_handle = _kernel32.CloseHandle
_close_handle.argtypes = (wintypes.HANDLE,)
_close_handle.restype = wintypes.BOOL
_final_path = _kernel32.GetFinalPathNameByHandleW
_final_path.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
_final_path.restype = wintypes.DWORD


class CsvExportError(ValueError):
    """Der Bericht oder das Exportziel kann nicht sicher verarbeitet werden."""


@dataclass(frozen=True)
class _ExportTarget:
    path: Path
    parent_ids: _DirectoryIds
    source_ids: _DirectoryIds
    backup_ids: _DirectoryIds
    file_state: tuple[int, int, int, int, int] | None


def _entry_key(entry: EntryResult):
    path = entry.relative_path.replace("\\", "/")
    return tuple(map(_component_key, path.split("/"))), _spelling_key(path), entry.entry_type.value


def _entry_row(entry: EntryResult) -> tuple:
    for size in (entry.source_size, entry.backup_size):
        if size is not None and (type(size) is not int or size < 0):
            raise CsvExportError("Der Bericht enthält eine ungültige Dateigröße.")
    for digest in (entry.source_sha256, entry.backup_sha256):
        if digest is not None and (not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
            raise CsvExportError("Der Bericht enthält einen ungültigen SHA-256-Wert.")
    detail = entry.detail
    if detail and not detail.startswith(_DETAIL_PREFIXES):
        detail = _DETAIL_PREFIXES[0 if entry.result is ResultKind.CHECK_ERROR else 1] + detail
    return (
        "ENTRY", "", "", "./" + entry.relative_path.replace("\\", "/"),
        entry.entry_type.value, entry.result.value, entry.source_size, entry.backup_size,
        entry.source_sha256, entry.backup_sha256, detail,
    )


def _existing_file_state(path: Path) -> tuple[int, int, int, int, int] | None:
    try:
        info = _fresh_info(path)
    except FileNotFoundError as error:
        if error.winerror != 2:  # ERROR_FILE_NOT_FOUND, kein verschwundener Elternpfad.
            raise
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_ino == 0 or info.st_dev == 0:
        raise CsvExportError("Die vorhandene Zieldatei ist keine eindeutig identifizierbare reguläre Datei.")
    if info.st_nlink != 1:
        raise CsvExportError("Die Zieldatei hat Hardlinks oder eine unbekannte Linkanzahl.")
    return _file_state(info)


def _export_target(source: _PathInput, backup: _PathInput, destination: _PathInput) -> _ExportTarget:
    raw = os.fspath(destination).replace("/", "\\")
    name = raw.rsplit("\\", 1)[-1]
    if not name or name in (".", "..") or os.path.isreserved(name):
        raise CsvExportError("Das Exportziel muss einen gültigen Dateinamen enthalten.")
    local = _local_path(raw)
    _, source_ids = _root_info(source)
    _, backup_ids = _root_info(backup)
    parent, parent_ids = _root_info(local.parent)
    if source_ids[-1] in parent_ids or backup_ids[-1] in parent_ids:
        raise CsvExportError("Der CSV-Bericht muss außerhalb von Quelle und Backup gespeichert werden.")
    if source_ids[-1] in backup_ids or backup_ids[-1] in source_ids:
        raise CsvExportError("Quelle und Backup müssen getrennte Verzeichnisbäume sein.")
    path = parent / local.name
    return _ExportTarget(path, parent_ids, source_ids, backup_ids, _existing_file_state(path))


def _hold_directory(path: Path, handles: ExitStack) -> int:
    # Keine Löschfreigabe, damit das Verzeichnis nicht umbenannt werden kann.
    handle = _create_file(
        str(path), _FILE_LIST_DIRECTORY, _FILE_SHARE_READ | _FILE_SHARE_WRITE, None, _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    if handle == _INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    handles.callback(_close_handle, handle)
    return handle


def _confirm_directory(path: Path, identity: tuple[int, int]) -> None:
    info = _fresh_info(path)
    if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != identity:
        raise CsvExportError("Der Elternpfad oder das Laufwerk des Exportziels hat sich geändert.")


def _hold_target_parent(target: _ExportTarget, handles: ExitStack) -> Path:
    parent = target.path.parent
    volume_handle = _hold_directory(Path(parent.anchor), handles)
    volume_name = ctypes.create_unicode_buffer(64)
    length = _final_path(volume_handle, volume_name, len(volume_name), _VOLUME_NAME_GUID)
    if length == 0:
        raise ctypes.WinError(ctypes.get_last_error())
    if length >= len(volume_name):
        raise CsvExportError("Die eindeutige Volume-Zuordnung des Exportziels fehlt.")
    directory = _local_path(volume_name.value.rstrip("\\") + "\\")
    if directory.parts != (directory.anchor,):
        raise CsvExportError("Der Volumepfad des Exportziels ist keine Laufwerkswurzel.")
    _confirm_directory(directory, target.parent_ids[0])

    for component, identity in zip(parent.parts[1:], target.parent_ids[1:], strict=True):
        directory /= component
        _confirm_directory(directory, identity)
        _hold_directory(directory, handles)
        _confirm_directory(directory, identity)
    return directory


def export_csv(report: RunReport, source: _PathInput, backup: _PathInput, destination: _PathInput) -> Path:
    """Speichere einen Bericht und gib den geprüften absoluten CSV-Pfad zurück.

    source und backup sind die Wurzeln aus dem zugehörigen Lauf. destination ist
    ein absoluter lokaler Dateipfad in einem bestehenden Verzeichnis. Eine sicher
    bestätigte vorhandene reguläre Datei wird erst mit dem fertigen CSV ersetzt.
    Fehler beim Export werden separat als CsvExportError gemeldet.
    """
    if not isinstance(report.run_status, RunStatus) or any(
        not isinstance(entry.entry_type, EntryType) or not isinstance(entry.result, ResultKind)
        for entry in report.entries
    ):
        raise CsvExportError("Der Bericht enthält einen ungültigen Status oder Ergebnistyp.")

    try:
        target = _export_target(source, backup, destination)
        rows = [_entry_row(entry) for entry in sorted(report.entries, key=_entry_key)]
        with ExitStack() as handles:
            parent = _hold_target_parent(target, handles)
            physical_target = parent / target.path.name
            if _export_target(source, backup, destination) != target:
                raise CsvExportError("Das Exportziel oder eine Prüfwurzel hat sich geändert.")

            staged = None
            staged_id = None
            try:
                with NamedTemporaryFile(
                    mode="w", encoding="utf-8-sig", newline="", dir=parent,
                    prefix=".backupcheck-", suffix=".tmp", delete=False,
                ) as stream:
                    staged = Path(stream.name)
                    info = os.fstat(stream.fileno())
                    staged_id = (info.st_dev, info.st_ino)
                    writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")
                    writer.writerow(_HEADER)
                    complete = "true" if report.report_complete else "false"
                    writer.writerow(("RUN", report.run_status.value, complete) + ("",) * 8)
                    writer.writerows(rows)

                if _export_target(source, backup, destination) != target:
                    raise CsvExportError("Das Exportziel oder eine Prüfwurzel hat sich geändert.")
                staged_state = _existing_file_state(staged)
                if staged_state is None or staged_state[:2] != staged_id:
                    raise CsvExportError("Die temporäre CSV-Datei hat sich erkennbar geändert.")
                if _existing_file_state(physical_target) != target.file_state:
                    raise CsvExportError("Die Zieldatei hat sich erkennbar geändert.")
                if target.file_state is None:
                    staged.rename(physical_target)  # Windows überschreibt hier keine neu angelegte Datei.
                else:
                    staged.replace(physical_target)
                staged = None
            finally:
                if staged is not None:
                    remaining = _existing_file_state(staged)
                    if remaining is not None and remaining[:2] == staged_id:
                        staged.unlink(missing_ok=True)
    except (OSError, RootValidationError, FileCheckError, UnicodeError) as error:
        raise CsvExportError(f"CSV-Export fehlgeschlagen: {error}") from error
    return target.path
