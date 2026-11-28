# Development and verification

BackupCheck (BC-001) was developed as a simulated client project with four milestones and explicit scope and acceptance decisions.

| Milestone | Delivered work and recorded evidence |
| --- | --- |
| M1 · Requirements and fixture | Defined the comparison rules, Windows boundaries and test strategy. Created and checked a byte-exact [fixture](../tests/fixtures/basic/) with 12 files across two trees and seven expected results. Formally accepted. |
| M2 · Comparison engine | Implemented path validation, traversal, SHA-256 and error reporting. The Windows source regression confirmed 76 passed, 1 skipped, 0 failed. Formally accepted. |
| M3 · Desktop interface and CSV | Added Tkinter, progress, cancellation and CSV. The recorded final M3 source run had 142 passed, 1 skipped, 0 failed. Formally accepted. |
| M4 · Portable delivery | Produced the Windows x64 one-folder build, tested the packaged application in an isolated guest and prepared the German user guide. Development and delivery preparation were completed after M4 authorization. The archived project record ends with the final M4 package prepared for formal acceptance. |

## AI-assisted workflow

Codex assisted with implementation, tests and documentation in scoped work packages. Claude Code reviewed successive packages separately and, where documented, ran Windows checks and independent spot checks. The project owner relayed acceptance and scope decisions and authorized each subsequent milestone. Test counts below come from the recorded runs. BackupCheck itself performs the comparison locally using filesystem metadata and SHA-256.

## Windows source regression

The M4 build and system-test records each report **142 passed, 1 skipped, 0 failed** under Windows 11 x64 with Python 3.13.5 and pytest 9.2.0. The skipped case needed permission to create a real Windows file symlink. Automated tests cover equal-size content changes, relative-path matching, errors and incomplete scans, cancellation, CSV encoding and destination rules, and GUI behavior.

Run the suite in an interactive Windows session with Python 3.13 x64 and Tcl/Tk. Execute the following from the repository root.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install pytest==9.2.0
.\.venv\Scripts\python.exe -B -m pytest -q -ra -p no:cacheprovider
```

The [fixture manifest](../tests/fixtures/basic/EXPECTED_RESULTS.json) records expected paths, byte sizes and hashes. The tests work on temporary copies of fixture data. Git attributes preserve the fixture bytes across checkouts.

## Packaged application evidence

- The Windows x64 portable application started from the build output and a second local folder. Two builds made on the same host matched across all 986 paths, sizes and SHA-256 values.
- The application ran in an offline Windows 11 Enterprise 24H2 x64 Sandbox with no separate Python installation. The M1 comparison and CSV export also worked under an ordinary local standard account. Two additional, deliberately restricted tokens could start the UI but could not resolve the test drive.
- The EXE returned seven expected fixture rows and the expected six counters `3 / 1 / 2 / 1 / 0 / 0`. It produced a complete CSV report with seven entries and rejected exports into both input trees and to a locked target. Long local paths, file and structure errors, cancellation and controlled window closing were exercised.
- The Sandbox comparison completed with 2,401 files per tree, including one 768 MiB file per tree. Cancelling during enumeration yielded zero result rows. Cancelling during hashing yielded 40 confirmed rows and `ABORTED;false` in the CSV. For the 12 fixture files and all 4,802 files from the load case, the recorded path, size, modification time and SHA-256 agreed before and after comparison.

**Not tested in the packaged application:** SmartScreen behavior after download, physical USB devices and comparisons between separate drive roots, SMB/NAS and mapped network drives, live OneDrive placeholders or hydration, a separate real file symlink, loads near 50 GB per tree, standalone memory measurements, continuous network tracing, and a forced internal `FAILED` run. The offline test used a real NTFS offline attribute and a directory junction. Virtual FAT32/exFAT cases were exercised separately during source-level verification.

## Build configuration

[BackupCheck.spec](../BackupCheck.spec) and the [pinned build dependencies](../packaging/requirements-build.txt) describe the one-folder Windows build. The recorded build used an Anaconda-distributed Python 3.13.5 x64 interpreter, Tcl/Tk 8.6.14 and PyInstaller 6.22.3. To build locally with a compatible interpreter and an existing `.venv`, use the following commands.

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\packaging\requirements-build.txt
$env:PYTHONHASHSEED = '0'
$env:SOURCE_DATE_EPOCH = '1795824000'
.\.venv\Scripts\python.exe -B -m PyInstaller --clean --noconfirm .\BackupCheck.spec
```

The historical artifact contains 27,578,539 bytes across 986 files. Its unsigned EXE has SHA-256 `bc63c8dd280168fd723e89c608c6509bf298d8f3b9e3488104b3c0be70fa4768`. The release asset includes the package inventory and third-party notices. Its ZIP checksum is provided separately.
