# M1-Fixture `basic` – feste Vergleichserwartung

Zwei **tatsächlich angelegte** Bäume; Basisdaten in M2 **nur als Kopien** prüfen, nie verändern. `Quelle`: 6 Dateien, `Backup`: 6 Dateien, Union: 7 relative Pfade.

| Kategorie | Anzahl |
|---|---:|
| Identisch (auch in Unterordnern) | 3 |
| Fehlt im Backup | 1 |
| Inhalt unterschiedlich | 2 (eine gleich große, eine unterschiedlich große Datei) |
| Nur im Backup vorhanden | 1 |
| Prüffehler | 0 (Fehlersimulation erst ab M2) |

Sollwerte für alle sieben Pfade samt Größen und SHA-256 stehen in `EXPECTED_RESULTS.json` und `EXPECTED_RESULTS.csv`. Die Manifestpfade nutzen `/` als Trennzeichen. `.gitattributes` fixiert die tatsächlichen Fixture-Bytes gegenüber Git-Zeilenendekonvertierung. Die CSV mit `EXPECTED_RESULTS` ist **kein exportierter Anwendungslaufbericht**, sondern ausschließlich das M1-Sollwertmanifest. Case-/Link-/Reparse-/Fehler-/lange-Pfade-Fälle werden in M2 anhand temporärer Testkopien ergänzt.

**M1-Status:** Fixture erstellt und rechnerisch überprüft; **keine** Engine-, GUI- oder EXE-Tests durchgeführt.
