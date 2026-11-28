"""Datenmodelle für Fortschritt, Prüfergebnisse und Laufstatus."""

from dataclasses import dataclass
from enum import StrEnum


class ResultKind(StrEnum):
    IDENTICAL = "Identisch"
    MISSING_IN_BACKUP = "Fehlt im Backup"
    DIFFERENT_CONTENT = "Inhalt unterschiedlich"
    ONLY_IN_BACKUP = "Nur im Backup vorhanden"
    CHECK_ERROR = "Prüffehler"


class EntryType(StrEnum):
    FILE = "FILE"
    DIRECTORY = "DIRECTORY"
    LINK = "LINK"
    SPECIAL = "SPECIAL"
    CONFLICT = "CONFLICT"


class RunStatus(StrEnum):
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_ERRORS = "COMPLETED_WITH_ERRORS"
    ABORTED = "ABORTED"
    FAILED = "FAILED"


class ProgressPhase(StrEnum):
    SCANNING = "Ordner erfassen"
    COMPARING = "Dateien prüfen"


@dataclass(frozen=True, slots=True)
class ComparisonProgress:
    """Bearbeitete Schritte der aktuellen Phase. None steht für eine unbekannte Gesamtzahl."""

    phase: ProgressPhase
    completed_steps: int = 0
    total_steps: int | None = None


@dataclass(frozen=True)
class EntryResult:
    relative_path: str
    entry_type: EntryType
    result: ResultKind
    source_size: int | None = None
    backup_size: int | None = None
    source_sha256: str | None = None
    backup_sha256: str | None = None
    detail: str = ""


@dataclass(frozen=True)
class RunReport:
    run_status: RunStatus
    entries: tuple[EntryResult, ...] = ()
    detail: str = ""

    def __post_init__(self) -> None:
        entries = tuple(self.entries)
        if self.run_status is RunStatus.COMPLETED and (
            self.detail or any(
                entry.result == ResultKind.CHECK_ERROR or entry.entry_type != EntryType.FILE
                for entry in entries
            )
        ):
            raise ValueError("Ein vollständiger Lauf darf keine Prüffehler oder ungeklärten Bereiche enthalten.")
        object.__setattr__(self, "entries", entries)

    @property
    def report_complete(self) -> bool:
        return self.run_status is RunStatus.COMPLETED

    @property
    def file_counts(self) -> dict[ResultKind, int]:
        counts = dict.fromkeys(ResultKind, 0)
        for entry in self.entries:
            if entry.entry_type is EntryType.FILE:
                counts[entry.result] += 1
        return counts

    @property
    def structure_error_count(self) -> int:
        return sum(
            entry.entry_type is not EntryType.FILE and entry.result is ResultKind.CHECK_ERROR
            for entry in self.entries
        )
