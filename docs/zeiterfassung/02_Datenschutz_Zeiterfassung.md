# Datenschutz bei der Arbeitszeiterfassung

> 中文说明：本文件有三部分：
> - A. 发给员工的数据保护告知书（DSGVO 第 13 条，德中双语）；
> - B. 处理活动清单条目（DSGVO 第 30 条）；
> - C. 打卡定位的数据保护影响评估（DSFA，DSGVO 第 35 条）简版。
>
> 方括号内容由公司填写；正式使用前请数据保护顾问审阅。

---

## A. Information nach Art. 13 DSGVO – Arbeitszeiterfassung / 工时记录数据保护告知

**Verantwortlicher / 数据控制者：** [Firma, Anschrift, E-Mail]
**Datenschutzbeauftragter / 数据保护专员：** [Name, Kontakt – falls bestellt]

**1. Welche Daten / 收集哪些数据**
- Name, Personalnummer, Einsatzort / 姓名、工号、工作地点
- Beginn, Ende, Pausen und Dauer der Arbeitszeit, Kommen- und Gehen-Buchungen / 上下班时间、休息时间、工时、打卡记录
- Beim Buchen per Smartphone einmalig der Standort (Koordinaten, Genauigkeit, Entfernung zum Einsatzort) – **keine laufende Ortung** / 用手机打卡时只记录打卡那一刻的位置，**不做持续定位**
- Bestätigungen und Widersprüche zum Monatsnachweis inkl. Zeitpunkt und IP-Adresse / 对月度工时单的确认或异议，以及时间和 IP 地址
- Protokoll aller Änderungen an Zeitdaten (wer, wann, was) / 所有工时修改的留痕（谁、何时、改了什么）

**2. Zwecke und Rechtsgrundlagen / 目的与法律依据**
- Erfüllung gesetzlicher Aufzeichnungspflichten (§ 16 ArbZG, § 17 MiLoG, § 3 ArbSchG) – Art. 6 Abs. 1 lit. c DSGVO
- Lohnabrechnung und Durchführung des Arbeitsverhältnisses – Art. 6 Abs. 1 lit. b DSGVO, § 26 BDSG
- Abrechnung gegenüber Kunden, bei denen Sie eingesetzt sind (nur Zeiten, keine Standortdaten) – Art. 6 Abs. 1 lit. b, f DSGVO
- Standortprüfung beim Buchen: Nachweis, dass am Einsatzort gebucht wurde – Art. 6 Abs. 1 lit. f DSGVO. Unser berechtigtes Interesse ist die Verhinderung falscher Buchungen.
- Nachweis der Richtigkeit der Aufzeichnungen (Änderungsprotokoll, Zeitstempel) – Art. 6 Abs. 1 lit. c, f DSGVO

**3. Empfänger / 接收方**
- Personalabteilung, Lohnbüro und zuständige Lagerleitung
- Steuerberater / DATEV
- Kunden des Einsatzorts (nur bestätigte Zeiten)
- Behörden bei Prüfungen (Zoll/FKS, Finanzamt, Rentenversicherung)
- Auftragsverarbeiter: Hosting [Railway Corp., USA – Standardvertragsklauseln / EU-US Data Privacy Framework prüfen], E-Mail-Versand [Anbieter], Zeitstempeldienst [Anbieter, erhält nur einen Hash-Wert, keine Personendaten]

**4. Speicherdauer / 保存期限**
- Zeitdaten mindestens 2 Jahre; als Lohnunterlagen bis Ende des [6.] Folgejahres
- Standortkoordinaten werden nach [90] Tagen automatisch entfernt
- Einzelheiten: Verfahrensdokumentation Abschnitt 7

**5. Ihre Rechte / 您的权利**
- Auskunft (Art. 15), Berichtigung (Art. 16), Löschung (Art. 17), Einschränkung (Art. 18), Widerspruch gegen Verarbeitungen auf Grundlage berechtigter Interessen (Art. 21) und Beschwerde bei der Aufsichtsbehörde [Landesbeauftragte für Datenschutz, z. B. LDI NRW]
- Ihre Zeitdaten können Sie jederzeit im Portal unter „工时单 / Arbeitszeitnachweis“ einsehen und exportieren。您可随时在员工端「工时单」查看并导出自己的全部记录。

**6. Pflicht zur Bereitstellung / 是否必须提供**
- Die Zeiterfassung ist gesetzlich vorgeschrieben.
- Die Standortfreigabe ist nur für die Smartphone-Buchung erforderlich. Alternativ können Sie am Terminal im Lager buchen oder sich von der Lagerleitung erfassen lassen.
- 法律要求必须记录工时。手机打卡需要授权定位，也可以改用仓库终端打卡或由仓库负责人代为登记。

---

## B. Verzeichnis von Verarbeitungstätigkeiten (Art. 30 DSGVO) – Eintrag

| Feld | Inhalt |
|---|---|
| Bezeichnung | Arbeitszeiterfassung, Monatsnachweis, Änderungsjournal |
| Zwecke | gesetzliche Arbeitszeitaufzeichnung, Lohnabrechnung, Kundenabrechnung, Nachweis der Richtigkeit |
| Betroffene | eigene Beschäftigte, überlassene Beschäftigte von Subunternehmern |
| Datenkategorien | Stammdaten (Name, Personalnummer), Zeitdaten, Einsatzort, Buchungsstandort, Bestätigungen/Widersprüche inkl. IP, Änderungsprotokoll |
| Empfänger | siehe A.3 |
| Drittland | [Hosting USA – Garantien angeben] |
| Löschfristen | siehe Verfahrensdokumentation Abschnitt 7 |
| TOM | rollenbasierte Rechte, Vier-Augen-Freigabe, verschlüsselte Übertragung (HTTPS), verschlüsselte Sicherungen, append-only Journal mit Hash-Kette und Datenbank-Trigger, täglicher externer Zeitstempel, Anmeldebegrenzung gegen Passwortraten, Sitzungsende bei Passwortänderung |

---

## C. Datenschutz-Folgenabschätzung (Kurzfassung) – Standortprüfung beim Buchen

**Beschreibung.**
- Beim Kommen/Gehen per Smartphone sendet das Gerät einmalig die Koordinaten. Der Server berechnet die Entfernung zum hinterlegten Einsatzort und speichert Koordinaten, Genauigkeit und Entfernung zur Buchung.
- Es findet keine fortlaufende Ortung, keine Bewegungsprofilbildung und keine Verwendung für Leistungs- oder Verhaltenskontrolle statt.

**Notwendigkeit und Verhältnismäßigkeit.**
- Ziel: verlässliche Zeitaufzeichnung (EuGH C-55/18 „objektiv, verlässlich“) und Verhinderung von Buchungen außerhalb des Einsatzorts.
- Mildere Mittel: Terminal-Buchung im Lager und Erfassung durch die Lagerleitung bleiben möglich.
- Datenminimierung: ein einziger Messpunkt je Buchung; Koordinaten werden nach [90] Tagen automatisch entfernt.

**Risiken für Betroffene.**
- Rückschluss auf den Aufenthaltsort außerhalb des Betriebs, wenn außerhalb gebucht wird: gering, nur Zeitpunkt der Buchung.
- Missbrauch durch Vorgesetzte: Zugriff nur für berechtigte Rollen; Koordinaten werden nach Frist automatisch entfernt.
- Fehlzuordnung durch ungenaues GPS: Genauigkeit wird gespeichert; Abweichungen werden nicht automatisch sanktioniert.

**Maßnahmen.**
- Rollenrechte
- automatische Entfernung der Koordinaten nach Frist
- Information nach Teil A
- Alternative Buchungswege
- Betriebsvereinbarung (falls Betriebsrat), Verwendungsverbot für Verhaltens- und Leistungskontrolle

**Ergebnis.** Restrisiko [gering] bei Umsetzung der Maßnahmen. Bewertung durch [Name, Datum]; erneute Prüfung bei Änderungen.
