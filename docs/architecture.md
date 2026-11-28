# Architecture

| Module | Responsibility |
| --- | --- |
| [compare.py](../src/backupcheck/compare.py) | Local Windows path validation, traversal, path matching and SHA-256 |
| [models.py](../src/backupcheck/models.py) | Result categories, entry types, progress and report completeness |
| [gui.py](../src/backupcheck/gui.py) | Tkinter folder selection, progress, cancellation and result details |
| [export_csv.py](../src/backupcheck/export_csv.py) | Report serialization and validation of the output location |

## Local paths and content comparison

1. Validate the two roots as distinct, non-overlapping directories on verifiably local fixed or removable storage. The checks use Windows path resolution and directory identities to account for aliases. UNC paths and mapped network drives are rejected.
2. Enumerate both trees before deriving one-sided results. Reparse points, offline entries and recall attributes are screened before reading file content or descending into subdirectories. An inaccessible or conflicting subtree produces a structure error and suppresses one-sided claims about its descendants.
3. Match components case-insensitively with Windows `CompareStringOrdinal(..., TRUE)`. `Rechnung.PDF` and `rechnung.pdf` match. `Straße.txt` and `Strasse.txt` remain distinct. Collisions within a tree become check errors.
4. Hash readable files in blocks with `hashlib.sha256`. An identical result requires two complete, matching digests. Detectable file changes and read failures produce check errors. The implementation compares live files, so concurrent changes can prevent a consistent view of the two directories.

The Tkinter main thread drains a queue from the comparison worker. A `threading.Event` signals cancellation during scanning or between read operations. An in-flight Windows I/O call can delay cancellation. If scanning stops early, the report avoids classifying one-sided files from incomplete inventories. If hashing stops, the report retains confirmed results.

## Reports

The five file outcomes are identical, missing from backup, different content, backup only, and check error. A blocked folder or file-versus-folder conflict is counted separately as a structure error. A completed comparison can still find missing, different or extra files.

| Run status | `report_complete` | Meaning |
| --- | --- | --- |
| `COMPLETED` | `true` | Comparison completed without check errors |
| `COMPLETED_WITH_ERRORS` | `false` | File or structure errors limit the report |
| `ABORTED` | `false` | The user cancelled the run |
| `FAILED` | `false` | An unexpected error interrupted a started run |

CSV uses UTF-8 with BOM, semicolons and CRLF. It always starts with a header and a `RUN` record, followed by the available `ENTRY` records. Relative paths use a `./` prefix to keep filenames from becoming spreadsheet formulas. The exporter checks the selected destination against both report roots and verifies directory identities again before writing. See the [CSV columns and export behavior](21_M4_Bedienungsanleitung.md#4-csv-bericht-speichern-und-lesen).
