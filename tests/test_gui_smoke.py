import json
import shutil
import time
import tkinter as tk
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import Mock
from _winapi import CreateJunction

import pytest

from backupcheck import compare, gui
from backupcheck.models import ComparisonProgress, EntryResult, EntryType, ProgressPhase, ResultKind, RunReport, RunStatus


@pytest.fixture(scope="module")
def tk_interpreter():
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def app(tk_interpreter):
    root = tk.Toplevel(tk_interpreter)
    root.withdraw()
    application = gui.BackupCheckApp(root)
    try:
        yield application
    finally:
        if window_exists(root):
            application.close()
            wait_until(root, lambda: not window_exists(root))


@pytest.fixture
def roots(tmp_path):
    source, backup = tmp_path / "Original", tmp_path / "Backup"
    source.mkdir()
    backup.mkdir()
    return source, backup


def window_exists(root):
    try:
        return bool(root.winfo_exists())
    except tk.TclError:
        return False


def wait_until(root, condition, *, timeout=8):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "Tk-Ereignis oder Worker-Abschluss ausgeblieben"
        root.update()
        time.sleep(0.005)


def start(app, roots):
    app.source.set(str(roots[0]))
    app.backup.set(str(roots[1]))
    app.start_button.invoke()


def finish(app):
    wait_until(app.root, lambda: app._worker is None)


def select_export_file(monkeypatch, destination):
    dialog = Mock(return_value=str(destination))
    monkeypatch.setattr(gui.filedialog, "asksaveasfilename", dialog)
    return dialog


def test_window_and_folder_selection_drive_real_m1_report(app, roots, monkeypatch):
    fixture = Path(__file__).parent / "fixtures" / "basic"
    for folder, copy in zip(("Quelle", "Backup"), roots, strict=True):
        shutil.copytree(fixture / folder, copy, dirs_exist_ok=True)
    app.root.deiconify()
    app.root.update()
    assert app.root.winfo_ismapped() and app.root.title() == "BackupCheck"
    assert app.start_button.cget("text") == "Prüfung starten"
    assert app.cancel_button.instate(["disabled"]) and app.export_button.instate(["disabled"])
    assert len(app.tree["columns"]) == 4
    assert set(app.count_values) == set(ResultKind)

    pick = Mock(side_effect=map(str, roots))
    monkeypatch.setattr(gui.filedialog, "askdirectory", pick)
    app.folder_controls[1].invoke()
    app.folder_controls[3].invoke()
    assert [call.kwargs["title"] for call in pick.call_args_list] == ["Originalordner auswählen", "Backupordner auswählen"]
    app.start_button.invoke()
    finish(app)

    report = app._compared.report
    assert report.run_status is RunStatus.COMPLETED and report.report_complete
    assert app.run_status.cget("text") == "Prüfung vollständig durchgeführt."
    assert app.difference_summary.cget("text") == "4 inhaltliche Abweichungen gefunden."
    assert app.difference_summary.cget("style") == "Difference.TLabel"
    assert [app.count_values[kind].get() for kind in ResultKind] == ["3", "1", "2", "1", "0"]
    assert app.structure_value.get() == "0"
    rows = [app.tree.item(item, "values") for item in app.tree.get_children()]
    cases = json.loads((fixture / "EXPECTED_RESULTS.json").read_text(encoding="utf-8"))["cases"]
    assert [tuple(map(str, row)) for row in rows] == [
        (case["relative_path"], case["expected_status"],
         "–" if case["source_bytes"] is None else str(case["source_bytes"]),
         "–" if case["backup_bytes"] is None else str(case["backup_bytes"]))
        for case in cases
    ]
    assert "SHA-256 Original:" in app.details.get("1.0", "end")
    assert report.entries[0].backup_sha256 in app.details.get("1.0", "end")
    assert [field.get() for field in app.report_path_fields] == list(map(str, roots))
    assert app.export_button.instate(["!disabled"])


def test_invalid_root_keeps_previous_report_and_creates_no_new_result(app, roots):
    start(app, (roots[0], roots[0]))
    finish(app)
    assert "identisch oder ineinander verschachtelt" in app.activity.cget("text")
    assert app._compared is None and app.export_button.instate(["disabled"])
    start(app, roots)
    finish(app)
    previous = app._compared
    start(app, (roots[0], roots[0]))
    finish(app)
    assert app._compared is previous
    assert "konnte nicht gestartet werden" in app.activity.cget("text")
    nested = roots[0] / "Unterordner"
    nested.mkdir()
    start(app, (roots[0], nested))
    finish(app)
    assert app._compared is previous
    assert "identisch oder ineinander verschachtelt" in app.activity.cget("text")


def test_file_and_structure_errors_are_visible_and_distinct(app, roots, monkeypatch):
    source, backup = roots
    (source / "NichtLesbar").touch()
    (source / "Typtest").touch()
    (backup / "Typtest").mkdir()
    (backup / "Typtest" / "Kind.txt").touch()
    real_open = open

    def deny(path, *args, **kwargs):
        if path.name == "NichtLesbar":
            raise PermissionError("Testzugriff verweigert")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(compare, "open", deny, raising=False)
    start(app, roots)
    finish(app)

    assert app._compared.report.run_status is RunStatus.COMPLETED_WITH_ERRORS
    assert "nicht zuverlässig geprüft" in app.run_status.cget("text")
    assert app.count_values[ResultKind.CHECK_ERROR].get() == "1"
    assert app.structure_value.get() == "1"
    assert app.difference_summary.cget("text") == "Abweichungen nur teilweise bewertbar."
    assert [app.tree.item(item, "values")[1] for item in app.tree.get_children()] == ["Prüffehler", "Struktur-Prüffehler"]
    assert "Testzugriff verweigert" in app.details.get("1.0", "end")
    app.tree.selection_set("1")
    app._show_details()
    assert "Datei-Ordner-Konflikt" in app.details.get("1.0", "end")


@pytest.mark.parametrize("phase", [ProgressPhase.SCANNING, ProgressPhase.COMPARING])
def test_real_engine_stays_responsive_and_cancels_in_both_phases(app, roots, monkeypatch, phase):
    for root in roots:
        for name in ("A.txt", "B.txt"):
            (root / name).write_bytes(name.encode())
    entered, release = Event(), Event()
    thread_ids = []

    def hold():
        thread_ids.append(get_ident())
        entered.set()
        assert release.wait(4), "Testbarriere wurde nicht freigegeben"

    if phase is ProgressPhase.SCANNING:
        original = compare._scan_tree

        def slow_scan(path, cancel):
            if not entered.is_set():
                hold()
            return original(path, cancel)

        monkeypatch.setattr(compare, "_scan_tree", slow_scan)
        expected = "Ordner erfassen"
        retained = []
    else:
        original = compare._hash_local_file

        def slow_hash(path, cancel, **kwargs):
            if path.name == "B.txt" and not entered.is_set():
                hold()
            return original(path, cancel, **kwargs)

        monkeypatch.setattr(compare, "_hash_local_file", slow_hash)
        expected = "Dateien prüfen · 1 / 2"
        retained = ["A.txt"]

    start(app, roots)
    try:
        wait_until(app.root, lambda: entered.is_set() and expected in app.activity.cget("text"))
        assert str(app.progress.cget("mode")) == ("indeterminate" if phase is ProgressPhase.SCANNING else "determinate")
        if phase is ProgressPhase.COMPARING:
            assert float(app.progress.cget("value")) == 1 and float(app.progress.cget("maximum")) == 2
        assert thread_ids == [app._worker.ident] and thread_ids[0] != get_ident()
        assert all(control.instate(["disabled"]) for control in (*app.folder_controls, app.start_button, app.export_button))
        worker = app._worker
        app.start()
        assert app._worker is worker
        heartbeats = []
        app.root.after(10, lambda: heartbeats.append(get_ident()))
        app.cancel_button.invoke()
        wait_until(app.root, lambda: heartbeats)
        assert heartbeats == [get_ident()] and worker.is_alive()
        assert app._compared is None and "Abbruch angefordert" in app.activity.cget("text")
        assert app.cancel_button.instate(["disabled"])
    finally:
        release.set()
    finish(app)
    assert app._compared.report.run_status is RunStatus.ABORTED
    assert [row.relative_path for row in app._compared.report.entries] == retained
    assert "Nur bestätigte Teilergebnisse" in app.run_status.cget("text")
    assert app.export_button.instate(["!disabled"])


def test_window_close_requests_cancel_and_waits_responsively(app, roots, monkeypatch):
    entered, release = Event(), Event()
    original = compare._scan_tree

    def blocked_scan(path, cancel):
        entered.set()
        assert release.wait(4)
        return original(path, cancel)

    monkeypatch.setattr(compare, "_scan_tree", blocked_scan)
    start(app, roots)
    try:
        wait_until(app.root, entered.is_set)
        worker, cancel = app._worker, app._cancel
        app.root.tk.call(app.root.protocol("WM_DELETE_WINDOW"))
        assert cancel.is_set() and worker.is_alive()
        assert "Fenster schließt nach Ende" in app.activity.cget("text")
        responded = Event()
        app.root.after(10, responded.set)
        wait_until(app.root, responded.is_set)
        assert window_exists(app.root)
    finally:
        release.set()
    wait_until(app.root, lambda: not window_exists(app.root))
    assert not worker.is_alive()


@pytest.mark.parametrize("outcome", ["report", "exception"])
def test_many_progress_messages_are_coalesced_without_losing_the_outcome(app, roots, monkeypatch, outcome):
    (roots[0] / "NurOriginal.txt").touch()
    actual_report = compare.compare_directories(*roots)

    def flood(source, backup, *, cancel, progress):
        progress(ComparisonProgress(ProgressPhase.SCANNING))
        for count in range(12_001):
            progress(ComparisonProgress(ProgressPhase.COMPARING, count, 12_000))
        if outcome == "exception":
            raise RuntimeError("Ausfall nach vielen Meldungen")
        return actual_report

    paint = Mock(wraps=app._show_progress)
    monkeypatch.setattr(app, "_show_progress", paint)
    monkeypatch.setattr(gui, "compare_directories", flood)
    start(app, roots)
    finish(app)

    assert 0 < paint.call_count < 12
    if outcome == "report":
        assert app._compared.report is actual_report
        assert app.count_values[ResultKind.MISSING_IN_BACKUP].get() == "1"
    else:
        assert app._compared is None
        assert "Ausfall nach vielen Meldungen" in app.activity.cget("text")


def test_export_uses_report_roots_and_prevents_parallel_work(app, roots, tmp_path, monkeypatch):
    (roots[1] / "Zusatz.txt").touch()
    start(app, roots)
    finish(app)
    compared = app._compared
    destination = tmp_path / "Bericht.csv"
    dialog = select_export_file(monkeypatch, destination)
    app.source.set(str(tmp_path))  # Export wäre gesperrt, wenn er dieses Feld statt der Berichtswurzel nutzte.
    app.backup.set("inzwischen geändert")
    entered, release = Event(), Event()
    real_export = gui.export_csv
    used_args = []

    def delayed_export(*args):
        used_args.extend(args)
        entered.set()
        assert release.wait(4)
        return real_export(*args)

    monkeypatch.setattr(gui, "export_csv", delayed_export)
    app.export_button.invoke()
    try:
        wait_until(app.root, entered.is_set)
        assert tuple(used_args) == (compared.report, *compare.validate_roots(*roots), str(destination))
        worker = app._worker
        app.start_export()
        app.start()
        assert app._worker is worker and worker.ident != get_ident()
        assert app.cancel_button.instate(["disabled"]) and app.start_button.instate(["disabled"])
        responded = Event()
        app.root.after(10, responded.set)
        wait_until(app.root, responded.is_set)
    finally:
        release.set()
    finish(app)

    assert dialog.call_count == 1
    assert app._compared is compared
    assert "RUN;COMPLETED;true" in destination.read_text(encoding="utf-8-sig")
    assert "CSV-Bericht gespeichert" in app.activity.cget("text")
    assert "\\\\?\\" not in app.activity.cget("text")


@pytest.mark.parametrize("status", [RunStatus.COMPLETED_WITH_ERRORS, RunStatus.ABORTED, RunStatus.FAILED])
def test_gui_can_export_confirmed_partial_reports(app, roots, tmp_path, monkeypatch, status):
    entry = EntryResult("Geprüft.txt", EntryType.FILE, ResultKind.MISSING_IN_BACKUP)
    report = RunReport(status, (entry,), detail="Testhinweis zum Teillauf")
    monkeypatch.setattr(gui, "compare_directories", Mock(return_value=report))
    start(app, roots)
    finish(app)
    target = tmp_path / "Teilbericht.csv"
    select_export_file(monkeypatch, target)
    app.export_button.invoke()
    finish(app)

    assert app._compared.report is report
    assert app.difference_summary.cget("text") == "1 inhaltliche Abweichung gefunden. Teilergebnis."
    assert f"RUN;{status.value};false" in target.read_text(encoding="utf-8-sig")
    assert "Testhinweis zum Teillauf" in app.details.get("1.0", "end")


@pytest.mark.parametrize("case, expected", [
    ("inside", "außerhalb beider Prüfbäume"), ("junction", "OneDrive-Umleitung"),
    ("locked", "Schließe die Zieldatei"), ("missing root", "Unzulässige Prüfwurzel"),
    ("surrogate", "lässt sich nicht als UTF-8 schreiben"),
])
def test_real_export_errors_are_explained_and_keep_the_report(app, roots, tmp_path, monkeypatch, case, expected):
    source, backup = roots
    destination = tmp_path / "Bericht.csv"
    if case == "surrogate":
        report = RunReport(RunStatus.COMPLETED, (EntryResult("Test\ud800.txt", EntryType.FILE, ResultKind.MISSING_IN_BACKUP),))
        monkeypatch.setattr(gui, "compare_directories", Mock(return_value=report))
    start(app, roots)
    finish(app)
    compared = app._compared
    junction = None
    lock = None

    try:
        if case == "inside":
            destination = source / destination.name
        elif case == "junction":
            junction = tmp_path / "UmgeleiteterOrdner"
            CreateJunction(str(backup), str(junction))
            destination = junction / destination.name
        elif case == "locked":
            destination.write_bytes(b"alt")
            lock = destination.open("rb")
        elif case == "missing root":
            source.rename(tmp_path / "Verschoben")
        select_export_file(monkeypatch, destination)
        app.export_button.invoke()
        finish(app)

        assert expected in app.activity.cget("text")
        assert app._compared is compared and app.export_button.instate(["!disabled"])
        if lock is None:
            assert not destination.exists()
        else:
            assert lock.read() == b"alt"
    finally:
        if lock is not None:
            lock.close()
        if junction is not None:
            junction.rmdir()


def test_close_waits_for_active_export_without_leaving_a_worker(app, roots, tmp_path, monkeypatch):
    start(app, roots)
    finish(app)
    destination = tmp_path / "Bericht.csv"
    select_export_file(monkeypatch, destination)
    entered, release = Event(), Event()
    real_export = gui.export_csv

    def delayed_export(*args):
        entered.set()
        assert release.wait(4)
        return real_export(*args)

    monkeypatch.setattr(gui, "export_csv", delayed_export)
    app.export_button.invoke()
    try:
        wait_until(app.root, entered.is_set)
        worker = app._worker
        app.close()
        assert window_exists(app.root)
        assert "schließt nach Ende des CSV-Exports" in app.activity.cget("text")
    finally:
        release.set()
    wait_until(app.root, lambda: not window_exists(app.root))
    assert not worker.is_alive() and destination.is_file()


def test_no_differences_are_confirmed_only_by_complete_reports(app, roots, monkeypatch):
    for root in roots:
        (root / "Identisch.txt").write_text("Gleicher Inhalt", encoding="utf-8")
    start(app, roots)
    finish(app)
    assert app.run_status.cget("text") == "Prüfung vollständig durchgeführt."
    assert app.difference_summary.cget("text") == "Keine inhaltlichen Abweichungen gefunden."
    assert app.difference_summary.cget("style") != "Difference.TLabel"

    for status in (RunStatus.ABORTED, RunStatus.FAILED, RunStatus.COMPLETED_WITH_ERRORS):
        monkeypatch.setattr(gui, "compare_directories", Mock(return_value=RunReport(status)))
        start(app, roots)
        finish(app)
        assert app.difference_summary.cget("text") == "Abweichungen nur teilweise bewertbar."
        assert app.difference_summary.cget("style") == "Difference.TLabel"


def test_long_paths_leave_five_full_rows_in_compact_windows(app, tmp_path):
    folder_name = "Kontrollierter_Ordner_mit_langem_Namen_"
    padding = max(0, 110 - len(str(tmp_path / folder_name / "Backup")))
    parent = tmp_path / (folder_name + "X" * padding)
    source, backup = parent / "Original", parent / "Backup"
    source.mkdir(parents=True)
    backup.mkdir()
    assert min(len(str(source)), len(str(backup))) >= 110
    for index in range(8):
        (source / f"Pruefdatei-{index}.txt").touch()
    app.root.deiconify()
    start(app, (source, backup))
    finish(app)
    path_height = app.report_path_fields[0].winfo_reqheight()

    for width, height in ((1080, 795), (1080, 698), (1080, 650), (1366, 768), (800, 650)):
        app.root.geometry(f"{width}x{height}")
        app.root.update()
        assert (app.root.winfo_width(), app.root.winfo_height()) == (width, height)
        rows = [app.tree.bbox(item) for item in app.tree.get_children()]
        assert sum(bool(row) and row[1] + row[3] <= app.tree.winfo_height() for row in rows) >= 5
        assert all(field.winfo_height() == path_height for field in app.report_path_fields)
        for widget in (app.start_button, app.cancel_button, app.export_button, app.details):
            assert widget.winfo_ismapped() and widget.winfo_height() > 1
            x = widget.winfo_rootx() - app.root.winfo_rootx()
            y = widget.winfo_rooty() - app.root.winfo_rooty()
            assert 0 <= x <= width - widget.winfo_width() and 0 <= y <= height - widget.winfo_height()

    assert (app.source.get(), app.backup.get()) == (str(source), str(backup))
    assert (app._compared.source, app._compared.backup) == compare.validate_roots(source, backup)
    for field, path in zip(app.report_path_fields, (source, backup), strict=True):
        assert field.instate(["readonly"])
        field.xview_moveto(1.0)
        field.selection_range(0, "end")
        assert field.xview()[0] > 0 and field.index("end") == len(str(path))
        assert field.get() == str(path)


def test_real_comparison_renders_and_scrolls_thousands_of_results(app, roots):
    for index in range(3200):
        (roots[0] / f"Fall-{index:04d}.txt").touch()
    app.root.deiconify()
    start(app, roots)
    wait_until(app.root, lambda: app._worker is None, timeout=30)
    assert app._compared.report.run_status is RunStatus.COMPLETED
    assert len(app.tree.get_children()) == 3200
    assert app.count_values[ResultKind.MISSING_IN_BACKUP].get() == "3.200"
    assert app.difference_summary.cget("text") == "3.200 inhaltliche Abweichungen gefunden."

    app.tree.see("3199")
    app.tree.selection_set("3199")
    app.root.update()
    assert app.tree.bbox("3199")
    assert "Fall-3199.txt" in app.details.get("1.0", "end")
