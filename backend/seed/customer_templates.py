"""甲方合同附件模板（类别 group，对客户）：服务水平协议 SLA、变更单 Change Order、作业 / 验收记录、价格调整通知。
见 docs/甲方合同附件_SLA与变更单.md。⚠ Muster：正式使用前请律师审核。"""

NOTE = "Muster – vor Verwendung rechtlich prüfen lassen（示例文本，使用前请律师审核）。"

_KOPF = """**{{entity.name}}** · {{entity.address}} — **{{counterparty.name}}** · {{counterparty.address}}
Zum Vertrag Nr. {{vertrag_nr|Nummer des Hauptvertrages}} vom {{vertrag_datum|Datum des Hauptvertrages}}
"""

TEMPLATES = [
    {
        "code": "KUNDE_SLA_ANLAGE",
        "name": "Anlage Service Level Agreement (SLA)（服务水平协议附件·对客户）",
        "category": "group", "language": "de",
        "description": "主合同的 SLA 附件：量化指标和目标、测量方式、排除事项、磨合期、减价阶梯（封顶）与奖励、月度报告和复盘、升级路径。承揽合同里只写结果，不写对工人的指挥。" + NOTE,
        "body": """# Anlage 1 – Service Level Agreement (SLA)

""" + _KOPF + """
## 1. Zweck und Geltung
Diese Anlage legt die messbaren Leistungskennzahlen (KPI) für die vom Auftragnehmer geschuldeten Leistungen fest. Der Auftragnehmer organisiert die Leistungserbringung eigenverantwortlich durch seine Teamleitung; Anforderungen des Auftraggebers richten sich ausschließlich an die Teamleitung des Auftragnehmers. Die SLA ändern den Charakter des Hauptvertrages (Werk- / Dienstvertrag) nicht.

## 2. Kennzahlen und Zielwerte
| Nr. | Kennzahl | Zielwert | Messung / Datenquelle | Messzeitraum |
|---|---|---|---|---|
| 1 | {{kpi1|KPI 1, z. B. Beginn der Containerentladung innerhalb des gebuchten Zeitfensters}} | {{ziel1|Zielwert 1, z. B. ≥ 95 % der Container}} | {{quelle1|Datenquelle 1, z. B. Yard-/Entladeprotokoll des Auftragnehmers}} | monatlich |
| 2 | {{kpi2|KPI 2, z. B. Entladedauer 40' HC Lose-Ware}} | {{ziel2|Zielwert 2, z. B. ≤ 4 Stunden ab Beginn}} | {{quelle2|Datenquelle 2}} | monatlich |
| 3 | {{kpi3|KPI 3, z. B. Kommissioniergenauigkeit}} | {{ziel3|Zielwert 3, z. B. ≥ 99,8 %}} | {{quelle3|Datenquelle 3, z. B. WMS Auftrags- und Ausnahmedaten}} | monatlich |
| 4 | {{kpi4|KPI 4, z. B. Beschädigungsquote}} | {{ziel4|Zielwert 4, z. B. ≤ 2 je 10.000 Einheiten}} | {{quelle4|Datenquelle 4, z. B. Wareneingangs- und Schadensprotokoll}} | monatlich |
| 5 | {{kpi5|KPI 5, z. B. Reaktionszeit auf Anfragen des Auftraggebers}} | {{ziel5|Zielwert 5, z. B. 2 Stunden an Arbeitstagen 7–18 Uhr}} | Ticket- / Nachrichtensystem | monatlich |

## 3. Ausschlüsse
Nicht in die Messung einbezogen werden Zeiten und Fälle, die der Auftragnehmer nicht zu vertreten hat, insbesondere: verspätete oder unvollständige Bereitstellung von Ware, Avisen, Etiketten, Systemzugängen, Toren oder Flächen durch den Auftraggeber oder Dritte; Störungen der Systeme des Auftraggebers; höhere Gewalt und Arbeitskampf; Volumen oberhalb von {{volumen|Vereinbartes Höchstvolumen je Tag / Woche, z. B. 6 Container je Tag}}. Wartezeiten aus diesen Gründen werden gemäß Hauptvertrag vergütet.

## 4. Einführungsphase
In den ersten {{einfuehrung|Dauer der Einführungsphase, z. B. 3}} Monaten ab Leistungsbeginn werden die Kennzahlen gemessen und berichtet, lösen jedoch keine Minderung aus.

## 5. Servicegutschriften und Bonus
(1) Wird ein Zielwert in einem Monat unterschritten, erhält der Auftraggeber eine Gutschrift auf das Monatsentgelt der betroffenen Leistung: Unterschreitung bis {{stufe1|Grenze Stufe 1, z. B. 2 Prozentpunkte}}: {{gutschrift1|Gutschrift Stufe 1, z. B. 1 %}}; darüber hinaus: {{gutschrift2|Gutschrift Stufe 2, z. B. 3 %}}.
(2) Die Gutschriften eines Monats sind insgesamt auf **{{cap|Obergrenze je Monat, z. B. 8 % des Monatsentgelts}}** begrenzt. Sie gelten denselben Sachverhalt betreffende Schadensersatzansprüche ab; die Haftungsregelungen des Hauptvertrages bleiben im Übrigen unberührt.
(3) Werden alle Kennzahlen eines Monats erreicht und Kennzahl {{bonus_kpi|Nr. der Bonus-Kennzahl}} um mindestens {{bonus_schwelle|Bonus-Schwelle, z. B. 1 Prozentpunkt}} übertroffen, erhält der Auftragnehmer einen Bonus von {{bonus|Bonus, z. B. 1,5 % des Monatsentgelts}}.
(4) Wird ein Zielwert in drei aufeinanderfolgenden Monaten erheblich (Stufe 2) unterschritten, kann der Auftraggeber den Hauptvertrag mit einer Frist von {{kuendigung_sla|Frist, z. B. 6 Wochen}} kündigen, sofern der Auftragnehmer die Ursachen nicht innerhalb von 30 Tagen nach schriftlicher Rüge abstellt.

## 6. Berichte und Review
Der Auftragnehmer stellt bis zum 5. Werktag des Folgemonats einen SLA-Bericht (Ist, Ziel, Abweichung, Ursache, Maßnahme) bereit. Einwendungen gegen die Messwerte sind innerhalb von 10 Werktagen in Textform zu erheben; danach gelten die Werte als anerkannt. Die Parteien halten monatlich ein Review-Gespräch ({{review|Teilnehmer / Dauer, z. B. Betriebsleitung beider Seiten, 15 Minuten}}).

## 7. Eskalation
Stufe 1: Teamleitung Auftragnehmer ↔ Schichtleitung Auftraggeber (3 Werktage) · Stufe 2: Betriebsleitung ↔ Betriebsleitung (3 Werktage) · Stufe 3: Geschäftsführung ↔ Geschäftsführung. Erst danach stehen den Parteien die vertraglichen Rechte offen.

{{besondere_vereinbarungen|Besondere Vereinbarungen (optional)}}

{{ort|Ort}}, den {{today}}

______________________________          ______________________________
{{entity.name}}                                        {{counterparty.name}}
""",
    },
    {
        "code": "KUNDE_CHANGE_ORDER",
        "name": "Änderungsvereinbarung / Change Order（变更单·对客户）",
        "category": "group", "language": "de",
        "description": "范围、数量、价格、时间、地点、模式的任何变化都用这张签字的变更单；没签回的额外工作按单次任务单计价。" + NOTE,
        "body": """# Change Order Nr. {{co_nr|Nummer der Änderungsvereinbarung}}

""" + _KOPF + """
| | |
|---|---|
| Betreff | {{betreff|Kurzbezeichnung der Änderung}} |
| Veranlasst durch | {{veranlasser|Auftraggeber / Auftragnehmer, Name}} |
| Datum der Anfrage | {{anfrage_datum|Datum der Anfrage}} |
| Gewünschter Wirkungsbeginn | {{wirkung_ab|Datum}} |

## 1. Änderung
| | bisher | neu |
|---|---|---|
| Leistungsumfang | {{umfang_alt|Bisheriger Leistungsumfang}} | {{umfang_neu|Neuer Leistungsumfang}} |
| Mengen / Volumen | {{menge_alt|Bisherige Mengen}} | {{menge_neu|Neue Mengen}} |
| Preise | {{preis_alt|Bisherige Preise}} | {{preis_neu|Neue Preise (netto)}} |
| Zeiten / Standort | {{zeit_alt|Bisherige Zeiten / Standort}} | {{zeit_neu|Neue Zeiten / Standort}} |

Begründung: {{grund|Grund der Änderung}}

## 2. Auswirkungen
Einmalige Kosten: {{einmalig|Einmalige Kosten netto oder „keine“}} · Personal / Ressourcen: {{personal|Auswirkung auf Personal und Ressourcen}} · Auswirkung auf SLA-Zielwerte: {{sla|Auswirkung auf SLA oder „keine“}} · Vorlaufzeit: {{vorlauf|Benötigte Vorlaufzeit}}

## 3. Regelungen
(1) Mit beiderseitiger Unterzeichnung wird diese Änderungsvereinbarung Bestandteil des Hauptvertrages; im Übrigen gilt der Hauptvertrag unverändert.
(2) Vor Unterzeichnung erbrachte zusätzliche Leistungen werden nach den Sätzen für Zusatzaufträge des Hauptvertrages vergütet.
(3) Die geänderten Preise gelten ab dem {{wirkung_ab}}; die Preisanpassungsklausel des Hauptvertrages bleibt anwendbar.

{{ort|Ort}}, den {{today}}

______________________________          ______________________________
{{entity.name}}                                        {{counterparty.name}}
""",
    },
    {
        "code": "KUNDE_LEISTUNGSNACHWEIS",
        "name": "Leistungsnachweis / Abnahmeprotokoll（作业与验收记录·对客户）",
        "category": "group", "language": "de",
        "description": "每天 / 每周的作业量、人数小时、等待时间、异常，双方签字；5 个工作日内不提异议视为验收——开票和争议的依据。" + NOTE,
        "body": """# Leistungsnachweis Nr. {{nachweis_nr|Nummer}} – Zeitraum {{zeitraum|Tag / Woche (von – bis)}}

""" + _KOPF + """
Standort: {{standort|Lager / Standort}} · Teamleitung Auftragnehmer: {{teamleitung|Name}} · Ansprechpartner Auftraggeber: {{ansprechpartner_ag|Name}}

## 1. Erbrachte Leistungen
| Datum | Leistung | Menge | Einheit | Bemerkung |
|---|---|---|---|---|
| {{datum1|Datum}} | {{leistung1|Leistung, z. B. Entladung Container MSKU…}} | {{menge1|Menge}} | {{einheit1|Einheit (Container / Palette / Karton / Stück / Auftrag)}} | {{bem1|Bemerkung (optional)}} |
| {{datum2|Datum (optional)}} | {{leistung2|Leistung (optional)}} | {{menge2|Menge (optional)}} | {{einheit2|Einheit (optional)}} | {{bem2|Bemerkung (optional)}} |
| {{datum3|Datum (optional)}} | {{leistung3|Leistung (optional)}} | {{menge3|Menge (optional)}} | {{einheit3|Einheit (optional)}} | {{bem3|Bemerkung (optional)}} |

## 2. Personaleinsatz (nur bei Vergütung nach Zeit / Arbeitnehmerüberlassung)
Eingesetzte Personen: {{personen|Anzahl}} · Stunden gesamt: {{stunden|Stunden}} · davon Nacht / Sonntag / Feiertag: {{sfn|Stunden (optional)}}

## 3. Wartezeiten und Störungen (vom Auftraggeber zu vertreten)
{{wartezeiten|Datum, Dauer, Grund – oder „keine“}}

## 4. Abweichungen / Schäden
{{abweichungen|Mengenabweichungen, Beschädigungen, fehlende Avise – oder „keine“}}

## 5. Abnahme
Der Auftraggeber bestätigt die oben genannten Leistungen als vertragsgemäß erbracht. Einwendungen sind innerhalb von 5 Werktagen nach Zugang in Textform zu erheben; danach gilt der Nachweis als anerkannt und ist Grundlage der Abrechnung.

{{ort|Ort}}, den {{today}}

______________________________          ______________________________
Auftragnehmer ({{entity.name}})                  Auftraggeber ({{counterparty.name}})
""",
    },
    {
        "code": "KUNDE_PREISANPASSUNG",
        "name": "Mitteilung über Preisanpassung（价格调整通知·对客户）",
        "category": "group", "language": "de",
        "description": "最低工资 / 集体合同上调时按合同调价条款通知客户：依据、旧价新价、生效日、附新价格表。数字来自「政策变更」页的影响评估。" + NOTE,
        "body": """# Mitteilung über Preisanpassung zum {{wirkung_ab|Datum des Inkrafttretens}}

**{{entity.name}}** · {{entity.address}}

{{counterparty.name}}
{{counterparty.address}}

{{ort|Ort}}, den {{today}}

Sehr geehrte Damen und Herren,

gemäß {{klausel|Preisanpassungsklausel des Vertrages, z. B. § 7 Abs. 2 des Rahmenvertrages Nr. …}} passen wir unsere Preise mit Wirkung zum **{{wirkung_ab}}** an.

**Anlass:** {{anlass|z. B. Anhebung des gesetzlichen Mindestlohns von 13,90 € auf 14,60 € je Stunde zum 01.01.2027 (+5,0 %) / Tariferhöhung GVP-Entgelttarifvertrag}}
**Berechnung:** Lohnkostenanteil {{lohnanteil|Lohnkostenanteil, z. B. 70 %}} × Erhöhung {{erhoehung|Erhöhung in %}} = Anpassung um **{{anpassung|Anpassung in %}}**.

| Leistung | bisheriger Preis (netto) | neuer Preis (netto) ab {{wirkung_ab}} |
|---|---|---|
| {{leistung1|Leistung 1}} | {{alt1|Bisheriger Preis 1}} | {{neu1|Neuer Preis 1}} |
| {{leistung2|Leistung 2 (optional)}} | {{alt2|Bisheriger Preis 2 (optional)}} | {{neu2|Neuer Preis 2 (optional)}} |
| {{leistung3|Leistung 3 (optional)}} | {{alt3|Bisheriger Preis 3 (optional)}} | {{neu3|Neuer Preis 3 (optional)}} |

Die vollständige neue Preisliste ist als Anlage beigefügt und ersetzt ab dem {{wirkung_ab}} die bisherige. Alle übrigen Vertragsbestimmungen bleiben unverändert. Für Rückfragen steht Ihnen {{ansprechpartner|Ansprechpartner/in, Telefon, E-Mail}} gern zur Verfügung.

Mit freundlichen Grüßen

{{entity.representative}}
{{entity.name}}
""",
    },
]
