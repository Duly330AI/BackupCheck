"""Tkinter-Oberfläche für lokale Backup-Prüfungen unter Windows."""

import re
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from tkinter import filedialog, font, ttk

from .compare import RootValidationError, compare_directories, validate_roots
from .export_csv import CsvExportError, export_csv
from .models import ComparisonProgress, EntryResult, EntryType, ProgressPhase, ResultKind, RunReport, RunStatus


_STATUS_TEXT = {
    RunStatus.COMPLETED: "Prüfung vollständig durchgeführt.",
    RunStatus.COMPLETED_WITH_ERRORS: "Prüfung beendet. Betroffene Dateien oder Ordner konnten nicht zuverlässig geprüft werden.",
    RunStatus.ABORTED: "Prüfung abgebrochen. Nur bestätigte Teilergebnisse werden angezeigt.",
    RunStatus.FAILED: "Prüfung durch einen schwerwiegenden Fehler unvollständig. Angezeigt werden bestätigte Teilergebnisse.",
}
_COUNT_LABELS = {
    ResultKind.IDENTICAL: "Identisch",
    ResultKind.MISSING_IN_BACKUP: "Fehlt im Backup",
    ResultKind.DIFFERENT_CONTENT: "Inhalt\nunterschiedlich",
    ResultKind.ONLY_IN_BACKUP: "Nur im Backup\nvorhanden",
    ResultKind.CHECK_ERROR: "Datei-\nPrüffehler",
}
_DIFFERENCE_KINDS = (ResultKind.MISSING_IN_BACKUP, ResultKind.DIFFERENT_CONTENT, ResultKind.ONLY_IN_BACKUP)
_POLL_MS = 25
_MESSAGES_PER_TICK = 2048
_BACKGROUND = "#edf2f7"
_INK = "#17263a"
_MUTED = "#455970"
_ACCENT = "#215d86"
_WARNING = "#8a421e"
_EXTENDED_PREFIX = "\\\\?\\"
_ESCAPED_EXTENDED_PREFIX = _EXTENDED_PREFIX.replace("\\", "\\\\")
_EXTENDED_DRIVE = re.compile(
    rf"(?:{re.escape(_EXTENDED_PREFIX)}|{re.escape(_ESCAPED_EXTENDED_PREFIX)})(?=[A-Za-z]:)"
)


@dataclass(frozen=True)
class _Compared:
    report: RunReport
    source: Path
    backup: Path


def _compare(source: str, backup: str, cancel: Event, messages: Queue) -> _Compared:
    source_root, backup_root = validate_roots(source, backup)
    report = compare_directories(source_root, backup_root, cancel=cancel, progress=messages.put_nowait)
    return _Compared(report, source_root, backup_root)


def _run_worker(messages: Queue, operation, args: tuple) -> None:
    try:
        outcome = operation(*args)
    except Exception as error:
        outcome = error.with_traceback(None)
    messages.put_nowait(outcome)


def _display(value: object) -> str:
    text = _EXTENDED_DRIVE.sub("", str(value))
    return text.encode("utf-8", errors="backslashreplace").decode("utf-8")


def _size(value: int | None) -> str:
    return "–" if value is None else f"{value:,}".replace(",", ".")


def _category(entry: EntryResult) -> str:
    return entry.result.value if entry.entry_type is EntryType.FILE else "Struktur-Prüffehler"


def _export_error(error: Exception) -> str:
    reason = _display(error).removeprefix("CSV-Export fehlgeschlagen: ")
    if isinstance(error.__cause__, UnicodeError):
        return "CSV-Export fehlgeschlagen. Ein Pfad oder Detail lässt sich nicht als UTF-8 schreiben.\n" + reason
    if getattr(error.__cause__, "winerror", None) in (5, 32, 33):
        return ("CSV-Export fehlgeschlagen. Windows verweigert den Zugriff. "
                "Schließe die Zieldatei, falls sie geöffnet ist, oder wähle einen beschreibbaren Ordner.")
    if "Reparse Point" in reason:
        return "CSV-Export abgelehnt. Wähle einen lokalen Ordner ohne Verknüpfung oder OneDrive-Umleitung.\n" + reason
    if "außerhalb von Quelle und Backup" in reason:
        return "CSV-Export abgelehnt. Wähle einen Ordner außerhalb beider Prüfbäume, bei Bedarf auf einem anderen lokalen Laufwerk."
    return "CSV-Export fehlgeschlagen.\n" + reason


class BackupCheckApp:
    def __init__(self, root: tk.Tk | tk.Toplevel) -> None:
        self.root = root
        self.source = tk.StringVar(root)
        self.backup = tk.StringVar(root)
        self._messages: Queue[ComparisonProgress | _Compared | Path | Exception] = Queue()
        self._worker: Thread | None = None
        self._cancel: Event | None = None
        self._outcome: _Compared | Path | Exception | None = None
        self._closing = False
        self._compared: _Compared | None = None
        self._animating = False
        self._compact = False

        root.title("BackupCheck")
        width = max(800, min(1080, root.winfo_screenwidth() - 80))
        height = max(650, min(795, root.winfo_screenheight() - 70))
        root.geometry(f"{width}x{height}")
        root.minsize(800, 650)
        root.configure(bg=_BACKGROUND)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._configure_style()
        self._build_widgets()
        root.bind("<Configure>", self._resize_layout)
        self._update_controls()

    def _configure_style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10))
        style.configure("TFrame", background=_BACKGROUND)
        style.configure("TLabel", background=_BACKGROUND, foreground=_INK)
        style.configure("Heading.TLabel", font=("Segoe UI", 14, "bold"))
        style.configure("Difference.TLabel", foreground=_WARNING, font=("Segoe UI", 10, "bold"))
        style.configure("Muted.TLabel", foreground=_MUTED)
        style.configure("Warning.TLabel", foreground=_WARNING)
        style.configure("TButton", padding=(12, 4))
        style.configure("Start.TButton", background=_ACCENT, foreground="white", bordercolor=_ACCENT)
        style.map("Start.TButton", background=[("disabled", "#d6e1ec"), ("active", "#184767")],
                  foreground=[("disabled", _MUTED)])
        style.configure("TEntry", padding=(5, 3))
        style.configure("ReportPath.TEntry", padding=(4, 1))
        style.configure("Horizontal.TProgressbar", background=_ACCENT, troughcolor="#dbe5ef")
        style.configure("Count.TFrame", background="white")
        style.configure("Count.TLabel", background="white", foreground=_INK)
        style.configure("CountValue.TLabel", background="white", foreground=_INK, font=("Segoe UI", 16, "bold"))
        style.configure("Structure.TFrame", background="#e1e9f2")
        style.configure("Structure.TLabel", background="#e1e9f2", foreground=_INK)
        style.configure("StructureValue.TLabel", background="#e1e9f2", foreground=_INK, font=("Segoe UI", 16, "bold"))
        self._line_height = font.Font(root=self.root, family="Segoe UI", size=10).metrics("linespace")
        style.configure("Treeview", rowheight=self._line_height + 5, fieldbackground="white")
        style.configure("Treeview.Heading", padding=(5, 3), font=("Segoe UI", 10, "bold"))

    def _build_widgets(self) -> None:
        content = ttk.Frame(self.root, padding=(16, 9))
        content.grid(sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(8, weight=1)
        self.folders_heading = ttk.Label(content, text="Prüfordner", style="Heading.TLabel")
        self.folders_heading.grid(row=0, sticky="w", pady=(0, 6))

        self.input_paths = ttk.Frame(content)
        self.input_paths.grid(row=1, sticky="ew")
        self.folder_controls = []
        self.input_rows = []
        for heading, value in (("Originalordner", self.source), ("Backupordner", self.backup)):
            label = ttk.Label(self.input_paths, text=heading)
            field = ttk.Entry(self.input_paths, textvariable=value, width=1)
            choose = ttk.Button(self.input_paths, text="Auswählen …",
                                command=lambda v=value, name=heading: self.choose_folder(v, name))
            self.input_rows.append((label, field, choose))
            self.folder_controls.extend((field, choose))
        self._layout_input_paths()

        actions = ttk.Frame(content)
        actions.grid(row=2, sticky="ew", pady=(6, 3))
        actions.columnconfigure(2, weight=1)
        self.start_button = ttk.Button(actions, text="Prüfung starten", style="Start.TButton", command=self.start)
        self.start_button.grid(row=0, column=0, sticky="w")
        self.cancel_button = ttk.Button(actions, text="Abbrechen", command=self.cancel)
        self.cancel_button.grid(row=0, column=1, padx=(8, 0), sticky="w")
        self.export_button = ttk.Button(actions, text="CSV exportieren …", command=self.start_export)
        self.export_button.grid(row=0, column=2, sticky="e")

        self.activity_frame = ttk.Frame(content)
        self.activity_frame.grid(row=3, sticky="ew", pady=(2, 5))
        self.activity_frame.columnconfigure(0, weight=1)
        self.activity = ttk.Label(self.activity_frame, text="Wähle Original- und Backupordner.", style="Muted.TLabel")
        self.activity.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        self.progress = ttk.Progressbar(self.activity_frame, length=210, mode="determinate")
        self.progress.grid(row=0, column=1, sticky="ne", pady=3)
        self.activity_frame.bind("<Configure>", lambda event: self.activity.configure(wraplength=max(180, event.width - 230)))
        ttk.Separator(content).grid(row=4, sticky="ew")

        status = ttk.Frame(content)
        status.grid(row=5, sticky="ew", pady=(5, 3))
        status.columnconfigure(1, weight=1)
        self.status_heading = ttk.Label(status, text="Laufstatus", font=("Segoe UI", 10, "bold"), width=16)
        self.status_heading.grid(row=0, column=0, sticky="nw", padx=(0, 10))
        self.run_status = ttk.Label(status, text="Noch kein Prüfbericht.", style="Muted.TLabel")
        self.run_status.grid(row=0, column=1, sticky="ew")
        status.bind("<Configure>", lambda event: self.run_status.configure(
            wraplength=max(200, event.width - self.status_heading.winfo_reqwidth() - 10)))
        self.report_roots = ttk.Frame(status)
        self.report_roots.grid(row=1, columnspan=2, sticky="ew", pady=(3, 0))
        self.report_roots.grid_remove()
        ttk.Label(self.report_roots, text="Bericht für", style="Muted.TLabel").grid(row=0, column=0, padx=(0, 8))
        self.report_path_fields = []
        self.report_paths = []
        for column, name in ((1, "Original"), (3, "Backup")):
            ttk.Label(self.report_roots, text=name, style="Muted.TLabel").grid(row=0, column=column, padx=(0, 4))
            value = tk.StringVar(self.root)
            field = ttk.Entry(self.report_roots, textvariable=value, state="readonly", width=1,
                              style="ReportPath.TEntry")
            field.grid(row=0, column=column + 1, sticky="ew", padx=(0, 10 if column == 1 else 0))
            self.report_roots.columnconfigure(column + 1, weight=1, uniform="report_paths")
            self.report_paths.append(value)
            self.report_path_fields.append(field)

        result_heading = ttk.Frame(content)
        result_heading.grid(row=6, sticky="ew", pady=(2, 4))
        result_heading.columnconfigure(1, weight=1)
        heading = ttk.Label(result_heading, text="Vergleichsergebnis", style="Heading.TLabel")
        heading.grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.difference_summary = ttk.Label(result_heading, style="Difference.TLabel")
        self.difference_summary.grid(row=0, column=1, sticky="ew")
        result_heading.bind("<Configure>", lambda event: self.difference_summary.configure(
            wraplength=max(140, event.width - heading.winfo_reqwidth() - 12)))
        counts = ttk.Frame(content)
        counts.grid(row=7, sticky="ew", pady=(0, 5))
        self.count_values = {}
        for column, kind in enumerate(ResultKind):
            self.count_values[kind] = self._count_tile(counts, column, _COUNT_LABELS[kind], "Count")
        self.structure_value = self._count_tile(counts, 5, "Struktur-\nPrüffehler", "Structure")

        table = ttk.Frame(content)
        table.grid(row=8, column=0, sticky="nsew")
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=("path", "category", "source", "backup"), show="headings", selectmode="browse", height=5)
        self.tree.grid(row=0, column=0, sticky="nsew")
        body_font = font.Font(root=self.root, family="Segoe UI", size=10)
        heading_font = font.Font(root=self.root, family="Segoe UI", size=10, weight="bold")
        category_width = max(body_font.measure(text) for text in (*ResultKind, "Struktur-Prüffehler")) + 12
        columns = (("path", "Relativer Pfad", "w", 345), ("category", "Kategorie", "w", category_width),
                   ("source", "Original (Bytes)", "e", 0), ("backup", "Backup (Bytes)", "e", 0))
        for name, title, anchor, preferred_width in columns:
            title_width = heading_font.measure(title) + 16
            width = max(preferred_width, title_width)
            self.tree.heading(name, text=title, anchor=anchor)
            self.tree.column(name, width=width, minwidth=title_width if name == "path" else width,
                             stretch=name == "path", anchor=anchor)
        vertical = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        horizontal = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self._show_details)

        detail_frame = ttk.Frame(content)
        detail_frame.grid(row=9, sticky="ew", pady=(4, 0))
        detail_frame.columnconfigure(1, weight=1)
        ttk.Label(detail_frame, text="Details", font=("Segoe UI", 10, "bold")).grid(
            row=0, column=0, sticky="nw", padx=(0, 10))
        self.details = tk.Text(detail_frame, height=5, wrap="word", padx=8, pady=5, font=("Segoe UI", 10),
                               bg="white", fg=_INK, relief="flat", state="disabled")
        detail_scroll = ttk.Scrollbar(detail_frame, orient="vertical", command=self.details.yview)
        self.details.configure(yscrollcommand=detail_scroll.set)
        self.details.grid(row=0, column=1, sticky="ew")
        detail_scroll.grid(row=0, column=2, sticky="ns")
        self._detail_text("Wähle eine Ergebniszeile aus.")

    def _count_tile(self, parent: ttk.Frame, column: int, label: str, style: str) -> tk.StringVar:
        parent.columnconfigure(column, weight=1, uniform="counts")
        tile = ttk.Frame(parent, padding=(8, 2), style=f"{style}.TFrame")
        tile.grid(row=0, column=column, sticky="nsew", padx=(0, 7 if column < 5 else 0))
        value = tk.StringVar(self.root, "–")
        ttk.Label(tile, textvariable=value, style=f"{style}Value.TLabel").grid(sticky="w")
        ttk.Label(tile, text=label, style=f"{style}.TLabel").grid(sticky="w")
        return value

    def _layout_input_paths(self) -> None:
        self.input_paths.columnconfigure(1, weight=1)
        self.input_paths.columnconfigure(4, weight=int(self._compact))
        for index, (label, field, choose) in enumerate(self.input_rows):
            row, column = (0, index * 3) if self._compact else (index, 0)
            label.grid(row=row, column=column, sticky="w", padx=(12 if column else 0, 8), pady=2)
            field.grid(row=row, column=column + 1, sticky="ew", pady=2)
            choose.grid(row=row, column=column + 2, padx=(6, 0), pady=2, sticky="ew")

    def _resize_layout(self, event) -> None:
        if event.widget is not self.root:
            return
        # Bei größerer Schrift wird der Platz schon bei höherem Fenster knapp.
        compact = event.height < max(730, self._line_height * 39)
        if compact != self._compact:
            self._compact = compact
            self.details.configure(height=2 if compact else 5)
            if compact:
                self.folders_heading.grid_remove()
            else:
                self.folders_heading.grid()
            self._layout_input_paths()

    def _update_controls(self) -> None:
        busy = self._worker is not None or self._closing
        previous_report = self._cancel is not None and self._compared is not None
        self.status_heading.configure(text="Vorheriger Lauf" if previous_report else "Laufstatus")
        for control in (*self.folder_controls, self.start_button):
            control.state(["disabled" if busy else "!disabled"])
        can_cancel = self._cancel is not None and not self._cancel.is_set() and not self._closing
        self.cancel_button.state(["!disabled" if can_cancel else "disabled"])
        self.export_button.state(["!disabled" if self._compared is not None and not busy else "disabled"])

    def _message(self, text: str, *, warning: bool = False) -> None:
        self.activity.configure(text=text, style="Warning.TLabel" if warning else "Muted.TLabel")
        if text:
            self.activity_frame.grid()
        else:
            self.activity_frame.grid_remove()

    def choose_folder(self, value: tk.StringVar, heading: str) -> None:
        if self._worker is not None or self._closing:
            return
        path = filedialog.askdirectory(parent=self.root, title=f"{heading} auswählen", mustexist=True)
        if path:
            value.set(path)

    def start(self) -> None:
        if self._worker is not None or self._closing:
            return
        source, backup = self.source.get(), self.backup.get()
        if not source.strip() or not backup.strip():
            self._message("Wähle einen Originalordner und einen Backupordner aus.", warning=True)
            return
        self._cancel = Event()
        self._message("Prüfordner werden geprüft …")
        self._animate_progress()
        self._launch(_compare, source, backup, self._cancel, self._messages)

    def start_export(self) -> None:
        compared = self._compared
        if self._worker is not None or self._closing or compared is None:
            return
        destination = filedialog.asksaveasfilename(
            parent=self.root, title="CSV-Prüfbericht speichern", defaultextension=".csv",
            initialfile="BackupCheck.csv", filetypes=(("CSV-Datei", "*.csv"),),
        )
        if not destination or self._worker is not None or self._closing:
            return
        self._message("CSV-Bericht wird geschrieben …")
        self._animate_progress()
        self._launch(export_csv, compared.report, compared.source, compared.backup, destination)

    def _launch(self, operation, *args) -> None:
        self._worker = Thread(target=_run_worker, args=(self._messages, operation, args), name="BackupCheck-I/O")
        self._update_controls()
        try:
            self._worker.start()
        except RuntimeError as error:
            self._finish(error)
            return
        self.root.after(_POLL_MS, self._poll)

    def _animate_progress(self) -> None:
        if not self._animating:
            self.progress.configure(mode="indeterminate", value=0)
            self.progress.start(14)
            self._animating = True

    def _stop_progress(self) -> None:
        if self._animating:
            self.progress.stop()
            self._animating = False

    def _show_progress(self, update: ComparisonProgress) -> None:
        if update.phase is ProgressPhase.SCANNING:
            self._animate_progress()
            self._message("Ordner erfassen …")
        else:
            self._stop_progress()
            self.progress.configure(mode="determinate", maximum=max(1, update.total_steps or 0), value=update.completed_steps)
            self._message(f"Dateien prüfen · {update.completed_steps} / {update.total_steps} Schritte")

    def _poll(self) -> None:
        latest = None
        if self._outcome is None:
            for _ in range(_MESSAGES_PER_TICK):
                try:
                    message = self._messages.get_nowait()
                except Empty:
                    break
                if isinstance(message, ComparisonProgress):
                    latest = message
                else:
                    self._outcome = message
                    break
        if self._outcome is not None and not self._worker.is_alive():
            outcome, self._outcome = self._outcome, None
            self._finish(outcome)
            return
        if latest is not None and self._cancel is not None and not self._cancel.is_set():
            self._show_progress(latest)
        self.root.after(_POLL_MS, self._poll)

    def _finish(self, outcome: _Compared | Path | Exception) -> None:
        exporting = self._cancel is None
        self._worker = None
        self._cancel = None
        self._stop_progress()
        self.progress.configure(mode="determinate", maximum=1, value=0)
        if self._closing:
            self.root.destroy()
            return

        if isinstance(outcome, _Compared):
            self._show_report(outcome)
            self._message("")
        elif isinstance(outcome, Path):
            self._message(f"CSV-Bericht gespeichert.\n{_display(outcome)}")
        elif exporting or isinstance(outcome, CsvExportError):
            self._message(_export_error(outcome), warning=True)
        elif isinstance(outcome, RootValidationError):
            self._message(f"Prüfung konnte nicht gestartet werden.\n{_display(outcome)}", warning=True)
        else:
            self._message(f"Prüfung fehlgeschlagen. Es liegt kein neuer Bericht vor.\n{_display(outcome)}", warning=True)
        self._update_controls()

    def _show_report(self, compared: _Compared) -> None:
        self._compared = compared
        report = compared.report
        self.run_status.configure(text=_STATUS_TEXT[report.run_status], style="TLabel" if report.report_complete else "Warning.TLabel")
        self.report_paths[0].set(_display(compared.source))
        self.report_paths[1].set(_display(compared.backup))
        for field in self.report_path_fields:
            field.xview_moveto(0)
        self.report_roots.grid()
        counts = report.file_counts
        differences = sum(counts[kind] for kind in _DIFFERENCE_KINDS)
        if differences:
            noun = "Abweichung" if differences == 1 else "Abweichungen"
            summary = f"{_size(differences)} inhaltliche {noun} gefunden."
            if not report.report_complete:
                summary += " Teilergebnis."
        elif report.report_complete:
            summary = "Keine inhaltlichen Abweichungen gefunden."
        else:
            summary = "Abweichungen nur teilweise bewertbar."
        self.difference_summary.configure(text=summary, style=(
            "Difference.TLabel" if differences or not report.report_complete else "TLabel"))
        for kind, variable in self.count_values.items():
            variable.set(_size(counts[kind]))
        self.structure_value.set(_size(report.structure_error_count))

        self.tree.delete(*self.tree.get_children())
        for index, entry in enumerate(report.entries):
            self.tree.insert("", "end", iid=str(index), values=(
                _display(entry.relative_path), _category(entry), _size(entry.source_size), _size(entry.backup_size),
            ))
        if report.entries:
            self.tree.selection_set("0")
            self.tree.focus("0")
            self.tree.see("0")
        self._show_details()

    def _show_details(self, _event=None) -> None:
        if self._compared is None:
            return
        report = self._compared.report
        selected = self.tree.selection()
        lines = []
        if report.detail:
            lines.append(f"Laufhinweis: {_display(report.detail)}")
        if selected:
            entry = report.entries[int(selected[0])]
            lines.extend((f"{_display(entry.relative_path)} · {_category(entry)}",
                          f"Größe in Bytes: Original {_size(entry.source_size)} · Backup {_size(entry.backup_size)}"))
            for label, digest in (("Original", entry.source_sha256), ("Backup", entry.backup_sha256)):
                if digest is not None:
                    lines.append(f"SHA-256 {label}: {digest}")
            if entry.detail:
                lines.append(f"{('Ursache' if entry.result is ResultKind.CHECK_ERROR else 'Hinweis')}: {_display(entry.detail)}")
        self._detail_text("\n".join(lines) if lines else "Der Bericht enthält keine Ergebniszeilen.")

    def _detail_text(self, text: str) -> None:
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)
        self.details.configure(state="disabled")

    def cancel(self) -> None:
        if self._cancel is not None and not self._cancel.is_set():
            self._cancel.set()
            self._message("Abbruch angefordert. Die laufende Operation wird beendet …", warning=True)
            self._update_controls()

    def close(self) -> None:
        if self._closing:
            return
        if self._worker is None:
            self.root.destroy()
            return
        self._closing = True
        if self._cancel is not None:
            self._cancel.set()
            self._message("Abbruch angefordert. Das Fenster schließt nach Ende der Prüfung …", warning=True)
        else:
            self._message("Das Fenster schließt nach Ende des CSV-Exports …")
        self._update_controls()


def main() -> None:
    root = tk.Tk()
    BackupCheckApp(root)
    root.mainloop()
