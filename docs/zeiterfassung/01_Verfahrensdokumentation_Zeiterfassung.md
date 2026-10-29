# Verfahrensdokumentation Arbeitszeiterfassung

> 中文说明：这是按 GoBD 要求编写的《程序说明文档》（Verfahrensdokumentation），供税务、海关（FKS）检查和劳动诉讼时出示，因此用德文。
> 方括号 [ ] 中的内容须由公司填写。系统做了重大修改后，须更新本文并在第 9 节记录版本。

| | |
|---|---|
| Unternehmen | [Firma, Anschrift] |
| System | Shenyi / YB-HR Betriebsplattform (Eigenentwicklung), Modul Arbeitszeiterfassung |
| Verantwortlich (fachlich) | [Name, Funktion – z. B. Leitung Personal] |
| Verantwortlich (technisch) | [Name, Funktion – Systemadministration] |
| Stand / Version | [Datum] / 1.0 |

## 1. Zweck und Rechtsgrundlagen

Das Verfahren dient der vollständigen Erfassung von Beginn, Ende und Dauer der täglichen Arbeitszeit aller eigenen und überlassenen Beschäftigten. Daraus werden außerdem die Lohnabrechnung und die Kundenabrechnung abgeleitet. Rechtsgrundlagen:

- § 3 Abs. 2 Nr. 1 ArbSchG (BAG 13.09.2022 – 1 ABR 22/21)
- § 16 Abs. 2 ArbZG
- § 17 MiLoG i. V. m. § 2a SchwarzArbG (Speditions-, Transport- und Logistikgewerbe)
- § 17c AÜG
- § 41 EStG, § 4 LStDV
- §§ 146, 147 AO und GoBD

## 2. Systemüberblick

| Komponente | Beschreibung |
|---|---|
| Anwendung | Web-Anwendung (FastAPI/Python, React), betrieben bei [Railway, Region …] |
| Datenbank | PostgreSQL; alle Zeitangaben werden mit der Serveruhr (NTP-synchronisiert) erzeugt, Protokollzeiten in UTC |
| Erfassungswege | (a) Kommen/Gehen-Buchung der Beschäftigten im Mitarbeiterportal mit Standortprüfung gegen den Einsatzort; (b) Erfassung bzw. Korrektur von Arbeitszeitnachweisen durch berechtigte Mitarbeiter (Lager, Personal); (c) automatische Nachweise aus Container-Einsätzen |
| Journal | Tabelle `time_record_audit`, siehe Abschnitt 5 |
| Monatsnachweis | Tabelle `work_time_statements` mit PDF-Archiv, siehe Abschnitt 6 |
| Datensicherung | Verschlüsselte Sicherung (`BACKUP_ENCRYPTION_KEY`), Intervall [24 h], Ziel [S3-Speicher / Verzeichnis], Aufbewahrung [..] |

## 3. Ablauf

1. **Erfassung.**
   - Die Beschäftigten buchen Kommen und Gehen; die Uhrzeit stammt vom Server, nicht vom Endgerät.
   - Lager oder Personal legen den Arbeitszeitnachweis an: Beginn, Ende, Pause und Stunden.
   - Bei Verstößen gegen §§ 3, 4, 5 ArbZG (Tageshöchstarbeitszeit, Pausen, Ruhezeit, Überschneidung) wird der Nachweis nicht verändert. Die tatsächliche Zeit wird gespeichert, die erfassende Person muss einen Grund angeben, und der Eintrag erscheint in der Compliance-Liste (`/api/v1/timesheets/arbzg-findings`).
   - Für Sonn- und Feiertagsarbeit erscheint ein Hinweis.
   - Unterschreitet der Stundensatz den geltenden Mindestlohn, wird die Erfassung abgelehnt.
2. **Freigabe** (Vier-Augen-Prinzip, Abschnitt 4).
   - Ablauf: Entwurf → Prüfung Lager → Prüfung Lohnbüro → freigegeben (`booked`).
   - Abgelehnte Nachweise bleiben mit Begründung erhalten.
3. **Dreiseitige Bestätigung.** Zeit und Menge werden von Beschäftigtem, Kunde und Arbeitgeber bestätigt. Nur vollständig bestätigte, freigegebene Zeiten fließen in Lohnabrechnung, DATEV-LODAS-Export und Kundenabrechnung ein.
4. **Monatsnachweis.**
   - Bis zum 3. des Folgemonats erzeugt das System je Beschäftigtem einen Arbeitszeitnachweis als PDF.
   - Die Beschäftigten bestätigen ihn im Portal oder widersprechen (Abschnitt 6).
5. **Korrekturen.**
   - Korrekturen sind nur bei Nachweisen im Status Entwurf oder abgelehnt möglich.
   - Bereits freigegebene Zeiten werden nicht überschrieben. Eine Korrektur erfolgt über Ablehnung und Neuerfassung.
   - Jede Änderung wird im Journal mit altem und neuem Wert protokolliert.
   - Ändert sich ein bereits ausgegebener Monatsnachweis, entsteht eine neue Fassung; die alte bleibt als „ersetzt“ erhalten.

## 4. Berechtigungen und Funktionstrennung

| Rolle | Erfassen | Freigabe Lager | Freigabe Lohnbüro | Monatsnachweis ausgeben | Journal prüfen |
|---|---|---|---|---|---|
| Beschäftigte (worker) | eigene Kommen/Gehen | – | – | bestätigen/widersprechen (nur eigene) | – |
| Lager (wh), Lagerleitung (mgr) | ja (eigener Bereich) | ja | – | – | – |
| Lohnbüro / Finanzen (fin) | – | – | ja | – | ja |
| Personal (hr) | ja | – | – | ja | ja |
| Administrator (admin) | ja | ja | ja | ja | ja, plus Tagesanker |

**Vier-Augen-Prinzip** (systemseitig erzwungen, Einstellung `timesheet_four_eyes`, Standard: an):

- Wer einen Nachweis erfasst hat, kann ihn nicht freigeben.
- Freigabe Lager und Freigabe Lohnbüro erfolgen durch verschiedene Personen.
- Niemand gibt eigene Arbeitszeiten frei.

**Zugriff auf die Datenbank außerhalb der Anwendung** (organisatorische Regel):

- Zugangsdaten zur Produktionsdatenbank und zum Hosting-Konto haben ausschließlich [Name 1] und [Name 2]. Beide sind nicht als Freigebende für Arbeitszeiten eingesetzt.
- Direkte Datenänderungen sind nur zur Störungsbeseitigung zulässig. Sie werden vorab im Änderungsprotokoll [Ort] mit Grund, Zeitpunkt und Person dokumentiert.
- Jede solche Änderung wird von der Journalprüfung als Abweichung angezeigt und ist dort zu erläutern.
- Bei Ausscheiden einer berechtigten Person werden die Zugangsdaten am selben Tag geändert.
- Das Hosting-Konto ist mit Zwei-Faktor-Anmeldung geschützt.

## 5. Unveränderbarkeit und Nachvollziehbarkeit (Journal)

- **Protokollierung.**
  - Jede Anlage, Änderung und Löschung eines Arbeitszeitnachweises oder einer Kommen/Gehen-Buchung schreibt in derselben Datenbanktransaktion einen Eintrag in `time_record_audit`.
  - Ein Eintrag enthält: Datensatz, Aktion, Benutzer, Rolle, Zeitpunkt (UTC), geänderte Felder (alt → neu), vollständiges Abbild des Datensatzes und Hash-Werte.
- **Hash-Kette.** `entry_hash = SHA-256(vorheriger entry_hash + Eintrag)`. Ein nachträglich geänderter, entfernter oder eingefügter Eintrag bricht die Kette.
- **Schreibschutz.** Ein Datenbank-Trigger verhindert UPDATE, DELETE und TRUNCATE auf dem Journal, auch für das Datenbankkonto der Anwendung.
- **Prüfung.**
  - `GET /api/v1/timesheets/audit/verify` berechnet die Kette neu und vergleicht jeden Nachweis mit seinem letzten Journaleintrag. Dadurch werden auch Änderungen erkannt, die an der Anwendung vorbei direkt in der Datenbank vorgenommen wurden.
  - Die Prüfung erfolgt [monatlich] durch [Lohnbüro]. Das Ergebnis wird [als PDF/Screenshot unter …] abgelegt.
- **Tagesanker.**
  - Einmal täglich wird der aktuelle Kopf-Hash von einem Zeitstempeldienst nach RFC 3161 signiert (`TSA_URL`, Anbieter: [qualifizierter Vertrauensdiensteanbieter, z. B. D-Trust]) und/oder per E-Mail an [Steuerberater / Betriebsrat] versandt (`ANCHOR_EMAIL_TO`).
  - Ein später neu aufgebautes Journal enthält die verankerten Hash-Werte nicht mehr; die Prüfung meldet das.
  - Offline-Prüfung eines Zeitstempels: `openssl ts -verify -digest <Kopf-Hash> -in journal-JJJJMMTT.tsr -CAfile <Zertifikatskette des Anbieters>`.
- **Datenbestand vor Einführung des Journals.** Bereits vorhandene Datensätze wurden bei Einführung einmalig mit der Aktion `baseline` aufgenommen.

## 6. Monatlicher Arbeitszeitnachweis und Bestätigung

- **Inhalt.**
  - Je Arbeitstag: Datum, Lager, Beginn, Ende, Pause, Stunden sowie erste Kommen- und letzte Gehen-Buchung.
  - Summen, Prüfsumme (SHA-256 des Inhalts) und der Journal-Stand bei Ausgabe.
  - Das PDF wird mit seinem SHA-256-Wert archiviert.
- **Bestätigen.** „Bestätigen“ im Portal bedeutet: Die Aufstellung ist vollständig und richtig. Zeitpunkt und IP-Adresse werden gespeichert und im Prüfprotokoll vermerkt.
- **Widerspruch.**
  - Der Widerspruch ist mit Begründung abzugeben. Personal prüft ihn.
  - Werden die Daten korrigiert, entsteht eine neue Fassung zur erneuten Bestätigung.
  - Andernfalls antwortet Personal schriftlich im System, und der Beschäftigte entscheidet erneut.
- **Einsicht und Export.** Beschäftigte können ihre sämtlichen Buchungen jederzeit im Portal einsehen und als CSV exportieren (`/api/v1/work-time/my/records.csv`).

## 7. Aufbewahrung und Löschung

| Daten | Frist | Grundlage |
|---|---|---|
| Arbeitszeitnachweise, Kommen/Gehen, Journal, Monatsnachweise | mind. 2 Jahre; als lohnrelevante Unterlage bis Ende des [6.] Kalenderjahres nach dem Jahr der Entstehung | § 16 ArbZG, § 17 MiLoG, § 41 EStG / § 4 LStDV, § 147 AO |
| Standortdaten der Buchung (Koordinaten, Genauigkeit) | automatisch nach [90] Tagen entfernt (Einstellung `clock_location_retention_days`); Buchung und Entfernung zum Einsatzort bleiben erhalten | Art. 5 Abs. 1 lit. c, e DSGVO |
| Tagesanker | wie Journal | – |

Die Löschung nach Fristablauf erfolgt [jährlich im Januar] durch [Person] nach Freigabe durch [Personal / Steuerberater]. Für Zeitdaten ist eine automatische Löschfunktion im System derzeit **nicht** umgesetzt (Stand Version 1.0); Standortkoordinaten werden automatisch entfernt (siehe Tabelle). Laufende Prüfungen, Rechtsstreitigkeiten und Aufbewahrungspflichten gehen der Löschung vor.

## 8. Datenzugriff durch Prüfer

- Für Prüfungen durch Finanzverwaltung, Zoll (FKS) oder Rentenversicherung werden Arbeitszeitnachweise je Beschäftigtem und Zeitraum als CSV, Excel oder PDF in deutscher Sprache bereitgestellt (Listen-Export und Monatsnachweise).
- Der Datenzugriff nach § 147 Abs. 6 AO (Z1–Z3) erfolgt über [Lesezugang / Export].

## 9. Änderungshistorie dieser Dokumentation

| Version | Datum | Änderung | Freigabe |
|---|---|---|---|
| 1.0 | [Datum] | Erstfassung: Journal, Tagesanker, Monatsnachweis, Vier-Augen-Prinzip | [Name] |
