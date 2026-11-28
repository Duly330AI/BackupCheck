# BackupCheck

BackupCheck is a Windows 11 desktop application for checking a local backup against its original folder. It matches files by relative path and reads them in blocks to calculate SHA-256 hashes, so it can detect content changes even when file sizes and timestamps match.

![BackupCheck showing seven file results and four content differences](docs/screenshots/comparison.png)

## What it reports

- Identical files, missing files, changed content, files found only in the backup, and check errors.
- Separate counts for file and folder-structure errors. The run status and the number of confirmed differences are shown independently.
- Scan and comparison progress, cooperative cancellation, and a CSV report with an explicit completeness flag.

The comparison reads both directory trees. CSV reports can be saved to a checked local location outside both trees. BackupCheck rejects network locations and skips reparse points, including OneDrive entries that retain the reparse attribute even when their contents are stored locally. See the [German user guide](docs/21_M4_Bedienungsanleitung.md) for details.

## Run BackupCheck

**Portable build.** When available, download the Windows x64 portable ZIP from [GitHub Releases](https://github.com/Duly330AI/BackupCheck/releases). Extract the ZIP, keep `_internal` next to `BackupCheck.exe`, and open the EXE. The portable build includes Python and Tk and runs with standard user rights. The UI is in German.

**From source.** Use Windows 11 x64 and Python 3.13 x64 with Tcl/Tk. Run the following from the repository root in PowerShell.

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
python -m backupcheck
```

To try the included example, copy `tests/fixtures/basic` to a local test folder. Compare its `Quelle` and `Backup` subfolders. Expect seven results, including four differences.

## Screenshots

| Screen | What it shows |
| --- | --- |
| [Start](docs/screenshots/start.png) | Folder selection and the initial report view |
| [Completed comparison](docs/screenshots/comparison.png) | Seven results with file counts, sizes and SHA-256 details |
| [CSV export](docs/screenshots/csv-export.png) | An exported report from the portable build |
| [Check errors](docs/screenshots/check-errors.png) | A file error, a structure error and an incomplete run |
| [Cancelled run](docs/screenshots/cancelled.png) | Confirmed partial results after cancellation |

## Development and verification

The application uses Python's standard library, including Tkinter and Win32 calls through `ctypes`. The repository includes the pytest suite, a small byte-exact fixture and the PyInstaller build configuration.

The documented Windows 11 source regression recorded **142 passed, 1 skipped, 0 failed**. The portable build was also tested in an offline Windows Sandbox without a standalone Python installation, including a full comparison and CSV export under a standard local account. See [milestones, AI-assisted development and verification](docs/development-and-verification.md) for the test scope, known gaps and commands. The [architecture notes](docs/architecture.md) explain path handling, hashing, cancellation and the CSV contract.

Third-party notices for the portable build are listed in [Drittlizenzen.md](packaging/Lizenzen/Drittlizenzen.md). The application source is presented for portfolio review.

## Kurzbeschreibung auf Deutsch

BackupCheck vergleicht zwei lokale Ordner unter Windows 11 anhand relativer Pfade und SHA-256. Die Anwendung zeigt fehlende, zusätzliche und inhaltlich abweichende Dateien sowie Prüffehler. Der Lauf lässt sich abbrechen und als CSV exportieren. [Bedienungsanleitung](docs/21_M4_Bedienungsanleitung.md)
