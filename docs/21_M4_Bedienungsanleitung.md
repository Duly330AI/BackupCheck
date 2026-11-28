# BackupCheck – Bedienungsanleitung

BackupCheck vergleicht die Dateien in zwei lokalen Ordnern samt Unterordnern. Sie sehen, welche Dateien im Backup fehlen, zusätzlich vorhanden sind oder einen anderen Inhalt haben. Geprüft wird jeweils anhand des relativen Pfads innerhalb der beiden Ordner.

## 1. Paket entpacken und Programm starten

Sie benötigen **Windows 11 x64** mit einem 64-Bit-Prozessor von Intel oder AMD. BackupCheck wird bereits mit seiner Laufzeit geliefert. Eine separate Python-Installation, ein Installer und Administratorrechte sind für den normalen Start nicht erforderlich. Zum Prüfen benötigen Sie Leserechte in beiden Ordnern. Für den CSV-Export brauchen Sie Schreibrechte am gewählten Ziel.

1. Klicken Sie im Explorer mit der rechten Maustaste auf das Lieferarchiv und wählen Sie **Alle extrahieren …**. Liegt das Paket schon als Ordner vor, kopieren Sie den vollständigen Ordner `BackupCheck`.
2. Öffnen Sie den entpackten Ordner `BackupCheck`. Darin liegen `BackupCheck.exe` und der Ordner `_internal`. Lassen Sie beide zusammen. Löschen oder verschieben Sie `_internal` nicht separat.
3. Öffnen Sie `BackupCheck.exe` per Doppelklick. Ist die Anwendung bereits entpackt und startet nicht, kontrollieren Sie zuerst, ob der vollständige Ordner `_internal` neben der EXE liegt.

Die EXE ist unsigniert. Je nach Herkunft der Datei und Windows-Einstellungen kann Windows vor dem Start warnen oder ihn blockieren. Beziehen Sie das Paket über den vereinbarten Lieferweg. Bei einer Warnung lassen Sie die Datei geschlossen, bis Sie die Herkunft mit dem Lieferanten oder Ihrer IT geklärt haben. Lassen Sie Windows-Schutzfunktionen eingeschaltet und beachten Sie die Richtlinien Ihres Geräts. [Microsoft zum Schutz vor unerwünschter Software](https://support.microsoft.com/en-us/windows/security/threat-malware-protection/protect-your-pc-from-unwanted-software)

## 2. Ordner auswählen und Prüfung starten

1. Klicken Sie neben **Originalordner** auf **Auswählen …** und wählen Sie den Ordner mit Ihren Originaldateien.
2. Klicken Sie neben **Backupordner** auf **Auswählen …** und wählen Sie den dazugehörigen Sicherungsordner. Sie können die vollständigen lokalen Pfade auch direkt in die beiden Felder eingeben.
3. Klicken Sie auf **Prüfung starten**. Die beiden Ordner müssen vorhanden und voneinander getrennt sein. Bei identischen, verschachtelten oder ungeeigneten Pfaden steht der Grund im Fenster. Erscheint „Prüfung konnte nicht gestartet werden“, prüfen Sie die Eingaben und korrigieren Sie den genannten Pfad.
4. Warten Sie auf den **Laufstatus** und das **Vergleichsergebnis**. Unter **Bericht für** stehen die Ordner des angezeigten Berichts. Beim Start einer weiteren Prüfung kann der bisherige Bericht noch als **Vorheriger Lauf** sichtbar sein. Wenn die neuen Pfade abgewiesen werden, bleibt der vorherige Bericht mit seinen eigenen Ordnern erhalten.

### Fortschritt und Abbruch

| Anzeige | Was passiert |
| --- | --- |
| **Ordner erfassen …** | BackupCheck erfasst die Dateien und Ordner beider Seiten. Die Gesamtzahl der Schritte steht noch nicht fest, deshalb bewegt sich der Balken ohne Prozentanzeige. |
| **Dateien prüfen · … Schritte** | BackupCheck arbeitet die erfassten Prüfschritte ab. Der Zähler gibt den Arbeitsfortschritt an. Dazu zählen auch bearbeitete Prüffehler. Die Anzeige erlaubt keine Vorhersage der Restzeit. |

Klicken Sie auf **Abbrechen**, wenn Sie die Prüfung beenden möchten. Warten Sie auf die Abbruchmeldung im **Laufstatus**. Ein langsamer oder hängender Windows-Leseaufruf kann das Ende verzögern. Beim Schließen des Fensters während der Prüfung fordert BackupCheck ebenfalls den Abbruch an und wartet auf das Ende.

Ein Abbruch bei der Ordnererfassung kann einen Bericht ohne Dateiergebnisse liefern. Bereits feststehende Fehler können angezeigt werden. Bei einem späteren Abbruch bleiben bereits bestätigte Ergebnisse erhalten. Ungeprüfte Dateien fehlen in der Liste. **Ein leerer Teilbericht oder eine Abweichungssumme von null bei einem Teilbericht reicht für keine Aussage über die Übereinstimmung aus.**

## 3. Ergebnisse beurteilen

**„Prüfung vollständig durchgeführt“ heißt, dass BackupCheck den Vergleich ohne Prüffehler abgeschlossen hat. Auch ein vollständiger Bericht kann Abweichungen enthalten.** Lesen Sie zusätzlich die Meldung neben **Vergleichsergebnis**. Die Zahl der inhaltlichen Abweichungen addiert fehlende, unterschiedliche und zusätzliche Dateien. Bei einem vollständigen Lauf zeigt „Keine inhaltlichen Abweichungen gefunden“, dass die geprüften Dateibestände nach den Vergleichsregeln übereinstimmen.

| Dateikategorie | Bedeutung |
| --- | --- |
| **Identisch** | Beide Dateien liegen am entsprechenden relativen Pfad, wurden vollständig gelesen und haben denselben SHA-256-Wert. |
| **Fehlt im Backup** | Die Datei wurde im Original gelesen. Am entsprechenden Pfad im erfassten Backup fehlt sie. |
| **Inhalt unterschiedlich** | Beide Dateien wurden vollständig gelesen. Ihre SHA-256-Werte unterscheiden sich. Das ist auch bei gleicher Dateigröße möglich. |
| **Nur im Backup vorhanden** | Die Datei wurde im Backup gelesen. Am entsprechenden Pfad im erfassten Original fehlt sie. |
| **Prüffehler** | Eine Datei oder ein dateiartiger Eintrag ließ sich nicht zuverlässig prüfen, etwa wegen fehlender Leserechte, eines Links oder einer erkannten Änderung. In der Übersicht zählt das Feld **Datei-Prüffehler** diese Fälle. |

**Struktur-Prüffehler** stehen in einer eigenen Kachel und als eigene Zeilen in der Tabelle. Ein solcher Fehler betrifft einen Pfad, etwa einen nicht lesbaren Ordner, eine Ordnerverknüpfung oder eine Datei, der an derselben Stelle ein Ordner gegenübersteht. Dateien im betroffenen Bereich können ungeprüft bleiben. BackupCheck leitet für ungeklärte Pfade keine Aussagen über fehlende oder zusätzliche Dateien ab. Prüffehler beschreiben ungeklärte Bereiche. Die Abweichungssumme enthält ausschließlich bestätigte Abweichungen.

| Status in der CSV | Was der Laufstatus bedeutet | Bericht vollständig |
| --- | --- | --- |
| `COMPLETED` | Die Prüfung wurde vollständig durchgeführt. Lesen Sie das Vergleichsergebnis für die Abweichungen. | `true` |
| `COMPLETED_WITH_ERRORS` | Die Prüfung ist beendet. Datei- oder Struktur-Prüffehler begrenzen die Aussage. | `false` |
| `ABORTED` | Die Prüfung wurde abgebrochen. Der Bericht enthält nur bestätigte Teilergebnisse, gegebenenfalls ohne Ergebniszeilen. | `false` |
| `FAILED` | Ein schwerwiegender Fehler unterbrach den bereits gestarteten Lauf. Eventuell bestätigte Teilergebnisse bleiben im Bericht. | `false` |

Klicken Sie auf eine Tabellenzeile, um **Details** zu sehen. `Unterordner/Datei.txt` ist ein Pfad ab dem jeweiligen Prüfordner. Die Spalten **Original (Bytes)** und **Backup (Bytes)** geben die ermittelten Größen an. Ein Strich steht für einen fehlenden oder unbekannten Wert. `0` bezeichnet eine leere Datei. SHA-256 ist ein aus dem Dateiinhalt berechneter Wert aus 64 Hexadezimalzeichen. Die Detailansicht zeigt verfügbare SHA-256-Werte sowie gegebenenfalls eine **Ursache**, einen **Hinweis** oder einen **Laufhinweis**.

## 4. CSV-Bericht speichern und lesen

1. Kontrollieren Sie unter **Bericht für**, dass Sie den gewünschten Bericht vor sich haben.
2. Klicken Sie auf **CSV exportieren …**. Die Schaltfläche wird verfügbar, sobald ein Bericht vorliegt und keine andere Aktion läuft.
3. Wählen Sie im Dialog **CSV-Prüfbericht speichern** einen vorhandenen, beschreibbaren lokalen Ordner **außerhalb beider geprüfter Ordner mitsamt ihrer Unterordner**. Geben Sie einen Dateinamen ein und bestätigen Sie **Speichern**. Mit einem neuen Dateinamen behalten Sie einen bereits gespeicherten Bericht. Für `D:\Pruefung\Original` und `D:\Pruefung\Backup` eignet sich `D:\Pruefung\Bericht.csv`, sofern die Anwendung den Zielordner sicher prüfen kann.
4. Achten Sie auf „CSV-Bericht gespeichert“ und den angezeigten Pfad. Den Bericht können Sie in einem Texteditor oder einer Tabellenkalkulation öffnen. Falls beim Öffnen alle Werte in einer Spalte landen, importieren Sie die Datei mit **UTF-8** und **Semikolon** als Trennzeichen.

Vollständige Berichte und vorhandene Teilberichte lassen sich exportieren. Nach der Kopfzeile steht immer die Zeile `RUN` mit `run_status` und `report_complete`. Das gilt auch bei null Ergebniszeilen. `false` bedeutet unvollständig. Die anschließenden Zeilen `ENTRY` enthalten Pfad, Eintragstyp, Kategorie, vorhandene Bytegrößen und SHA-256-Werte sowie gegebenenfalls einen Grund oder Hinweis. Datei-Prüffehler haben `entry_type=FILE` und `result=Prüffehler`. Struktur-Prüffehler haben ebenfalls `result=Prüffehler` und einen anderen Eintragstyp. Unbekannte oder fehlende Werte bleiben leer. Das Präfix `./` gehört zur CSV-Darstellung des relativen Pfads.

Das feste Format verwendet UTF-8 mit BOM, Semikolon, Windows-Zeilenenden (CRLF) und elf Spalten in dieser Reihenfolge.

```text
record_type;run_status;report_complete;relative_path;entry_type;result;source_size;backup_size;source_sha256;backup_sha256;detail
```

| Exportmeldung oder Ursache | Was Sie tun können |
| --- | --- |
| Ziel in Original oder Backup | Wählen Sie einen Ordner außerhalb beider Bäume. Die Sperre gilt auch, wenn der Zielpfad über einen anderen Namen auf denselben Ort verweist. |
| Reparse Point oder ungeeigneter Pfad | Wählen Sie einen vorhandenen, direkt erreichbaren lokalen Ordner ohne Umleitung und einen regulären Dateinamen. Netzlaufwerke sind gesperrt. |
| Windows verweigert den Zugriff | Schließen Sie die Zieldatei, falls sie geöffnet ist. Wählen Sie bei fehlenden Schreibrechten einen anderen Ordner oder einen neuen Dateinamen. |
| Ziel oder Prüfwurzel hat sich geändert | Prüfen Sie, ob die ursprünglichen Ordner und das Ausgabelaufwerk noch verfügbar sind. Starten Sie bei geänderten Prüfordnern einen neuen Vergleich. |
| Pfad oder Detail lässt sich nicht als UTF-8 schreiben | Die Meldung betrifft die CSV-Ausgabe. Der Bericht bleibt im Fenster lesbar. |

Ein fehlgeschlagener Export ändert den angezeigten Vergleichsbericht nicht. Wenn die beiden Prüfbäume ganze Laufwerke umfassen, etwa `C:\` und `E:\`, benötigen Sie für die CSV einen weiteren zulässigen lokalen Speicherort außerhalb beider Bäume. Ohne einen solchen Ort können Sie die Ergebnisse im Fenster lesen.

## 5. Sicherheit und Grenzen

- BackupCheck liest Original- und Backupdateien und verändert, kopiert, verschiebt oder löscht sie nicht. Der CSV-Export ist eine separate Schreiboperation am erlaubten Ausgabeort. Windows kann beim Lesen eigene Zugriffsmetadaten aktualisieren.
- Wählen Sie lokale Ordner auf internen Festplatten, SSDs oder lokal angeschlossenen USB-Datenträgern. Auch Laufwerkswurzeln sind möglich. Geschützte Bereiche können dort Prüffehler verursachen. UNC-Pfade, NAS und Netzlaufwerke mit Laufwerksbuchstaben werden abgewiesen. BackupCheck akzeptiert nur nachweisbar lokale Fest- oder Wechseldatenträger. Windows-Laufwerkstypen wie optische Laufwerke oder RAM-Datenträger werden abgewiesen. Je nach Laufwerks- und Dateisystemtyp kann Windows keine ausreichend eindeutige Zuordnung oder Verzeichnisidentität liefern. Dann lehnt BackupCheck den Pfad aus Sicherheitsgründen ab, auch wenn er im Explorer sichtbar ist.
- BackupCheck öffnet oder betritt keine Reparse Points. Windows verwendet diese Kennzeichnungen unter anderem für symbolische Links, Ordnerverknüpfungen (Junctions) und OneDrive-Einträge. Auch Offline- und Recall-Einträge, deren Daten Windows gegebenenfalls erst bereitstellen müsste, werden ausgelassen und als Prüffehler ausgewiesen. Eine betroffene Prüfwurzel oder ein betroffener Abschnitt ihres Pfads kann bereits vor dem Start abgewiesen werden.
- **OneDrive kann auch „Dokumente“, „Bilder“ und „Desktop“ betreffen.** Selbst bei **Immer auf diesem Gerät behalten** kann ein Eintrag weiterhin als Reparse Point gekennzeichnet sein. Ein betroffener Unterordner führt zu einem Struktur-Prüffehler, eine betroffene Datei zu einem Datei-Prüffehler. Reguläre lokale Dateien ohne diese Kennzeichnungen bleiben prüfbar. BackupCheck startet keine Cloud-Downloads und lädt keine Platzhalterinhalte nach.
- Lassen Sie Änderungen in beiden Ordnern während der Prüfung möglichst ruhen. BackupCheck erzeugt keine Momentaufnahme und erkennt nur beobachtbare Änderungen. Ein vollständiger Lauf garantiert bei gleichzeitigen Änderungen keinen konsistenten Gesamtstand aller Dateien.
- Geprüft werden Dateiinhalte. Leere Ordner sind nicht Gegenstand des Vergleichs. Gleiche SHA-256-Werte bestätigen die Inhaltsübereinstimmung eines Dateipaars. Bei Hardlinks können beide Pfade auf dieselbe Datei zeigen. Der Bericht belegt also keine physisch unabhängige Sicherung.
