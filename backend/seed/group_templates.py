"""集团 / 客户合同模板（类别 group），在「集团 › 模板」里选我方公司和对方生成。

⚠ Muster：正式使用前请劳动法律师和税务师审核。占位符 {{entity.*}} = 我方公司，{{counterparty.*}} = 对方（集团公司或客户），
{{key|标签}} = 生成时填写。"""

NOTE = "Muster – vor Verwendung rechtlich prüfen lassen（示例文本，使用前请律师审核）。"

_PARTEIEN = """Zwischen

**{{entity.name}}**, {{entity.address}}, {{entity.register}}, vertreten durch {{entity.representative}}
– nachfolgend „{{rolle_wir|Rollenbezeichnung unserer Gesellschaft, z. B. Verleiher / Auftragnehmer}}“ –

und

**{{counterparty.name}}**, {{counterparty.address}}, {{counterparty.register}}, vertreten durch {{counterparty.representative}}
– nachfolgend „{{rolle_gegen|Rollenbezeichnung der Gegenseite, z. B. Entleiher / Auftraggeber}}“ –"""

_SCHLUSS = """## Schlussbestimmungen
Änderungen und Ergänzungen dieses Vertrages bedürfen der Schriftform; dies gilt auch für die Aufhebung dieser Klausel. Mündliche Nebenabreden bestehen nicht. Sollte eine Bestimmung unwirksam sein oder werden, bleibt der Vertrag im Übrigen wirksam; die Parteien ersetzen die unwirksame Bestimmung durch eine wirksame, die dem wirtschaftlichen Zweck am nächsten kommt. Es gilt deutsches Recht. Gerichtsstand ist, soweit zulässig, der Sitz von {{entity.name}}. {{besondere_vereinbarungen|Besondere Vereinbarungen (optional)}}

{{ort|Ort}}, den {{today}}

______________________________          ______________________________
{{entity.name}}                                        {{counterparty.name}}"""

TEMPLATES = [
    {
        "code": "KUNDE_AUE_RAHMEN",
        "name": "Arbeitnehmerüberlassungsvertrag – Rahmenvertrag mit Kunde（派遣框架合同·对客户）",
        "category": "group", "language": "de",
        "description": "Rental 579 与客户的派遣框架合同，含 § 12 AÜG 的必备内容（明确写明派遣、派遣许可、每次派遣前书面写明员工、同工同酬、18 个月上限、罢工条款、劳动保护分工）。" + NOTE,
        "body": """# Rahmenvertrag über Arbeitnehmerüberlassung

""" + _PARTEIEN + """

## § 1 Gegenstand; Kennzeichnung als Arbeitnehmerüberlassung
(1) Der Verleiher überlässt dem Entleiher auf Grundlage dieses Rahmenvertrages und der jeweiligen Einzelüberlassungsvereinbarung Arbeitnehmer zur Arbeitsleistung. **Die Parteien bezeichnen die Überlassung ausdrücklich als Arbeitnehmerüberlassung im Sinne des § 1 Abs. 1 Satz 5 AÜG.**
(2) Der Verleiher besitzt die Erlaubnis zur Arbeitnehmerüberlassung nach § 1 AÜG ({{entity.aueg_permit}}). Er teilt dem Entleiher den Wegfall der Erlaubnis unverzüglich mit; die Folgen des § 12 Abs. 2 AÜG bleiben unberührt.
(3) Vor Beginn jeder Überlassung konkretisieren die Parteien die Person des Leiharbeitnehmers in Textform (Name, Qualifikation, Einsatzbeginn) – § 1 Abs. 1 Satz 6 AÜG. Ohne diese Konkretisierung findet kein Einsatz statt.

## § 2 Tätigkeit, Qualifikation, Einsatzort
(1) Die Leiharbeitnehmer werden für folgende Tätigkeiten überlassen: **{{taetigkeiten|Tätigkeiten, z. B. Lagerhelfer, Kommissionierer, Staplerfahrer}}**; erforderliche Qualifikation: {{qualifikation|Qualifikation, z. B. Staplerschein}}.
(2) Einsatzort: **{{einsatzort|Einsatzort (Lager / Anschrift)}}**. Arbeitszeit: {{arbeitszeit|Arbeitszeit / Schichtmodell}}; die Grenzen des Arbeitszeitgesetzes sind einzuhalten.
(3) Der Entleiher übt das arbeitsbezogene Weisungsrecht aus. Er darf die Leiharbeitnehmer nur mit den vereinbarten Tätigkeiten beschäftigen und nicht an Dritte weiterüberlassen.

## § 3 Höchstüberlassungsdauer, Equal Pay
(1) Die Überlassung desselben Leiharbeitnehmers an den Entleiher darf 18 aufeinanderfolgende Monate nicht überschreiten (§ 1 Abs. 1b AÜG), soweit nicht ein für den Entleiher geltender Tarifvertrag Abweichendes zulässt; der Entleiher teilt eine solche Regelung mit.
(2) Spätestens nach neun Monaten Überlassung erhalten die Leiharbeitnehmer das Arbeitsentgelt vergleichbarer Stammarbeitnehmer des Entleihers (§ 8 Abs. 4 AÜG). Der Entleiher übermittelt dem Verleiher auf Anfrage die hierfür erforderlichen Angaben (§ 12 Abs. 1 Satz 4 AÜG); die Vergütung nach § 6 passt sich entsprechend an.
(3) Auf das Arbeitsverhältnis der Leiharbeitnehmer finden die Tarifverträge der Zeitarbeit (GVP–DGB) Anwendung. Branchenzuschläge nach dem für den Entleiher einschlägigen Branchenzuschlagstarifvertrag werden weiterberechnet. Der Entleiher bestätigt die Zuordnung seines Betriebes: {{branche|Branche / Branchenzuschlagstarifvertrag (ja/nein, welcher)}}.

## § 4 Pflichten des Entleihers
(1) Der Entleiher ist für den Arbeitsschutz am Einsatzort verantwortlich (§ 11 Abs. 6 AÜG, § 8 ArbSchG): Gefährdungsbeurteilung des Arbeitsplatzes, Einweisung, persönliche Schutzausrüstung soweit arbeitsplatzbezogen, Erste Hilfe. Er informiert den Verleiher vor Einsatzbeginn über besondere Gefährdungen und erforderliche arbeitsmedizinische Vorsorge.
(2) Der Entleiher meldet Arbeitsunfälle unverzüglich dem Verleiher und wirkt an der Unfallanzeige mit.
(3) Der Entleiher setzt Leiharbeitnehmer nicht in einem unmittelbar durch Arbeitskampf betroffenen Betrieb ein (§ 11 Abs. 5 AÜG).
(4) Der Entleiher informiert die Leiharbeitnehmer über freie Arbeitsplätze (§ 13a AÜG) und gewährt Zugang zu Gemeinschaftseinrichtungen (§ 13b AÜG).

## § 5 Pflichten des Verleihers
Der Verleiher ist Arbeitgeber der Leiharbeitnehmer; er zahlt Vergütung, Sozialversicherungsbeiträge und Lohnsteuer, führt die Sofortmeldungen durch und stellt auf Verlangen Unbedenklichkeitsbescheinigungen (Finanzamt, Krankenkassen, Berufsgenossenschaft) vor. Er stellt nur Arbeitnehmer mit gültiger Arbeitserlaubnis zur Verfügung.

## § 6 Vergütung
(1) Der Entleiher zahlt je geleisteter Arbeitsstunde **{{stundensatz|Stundenverrechnungssatz netto (EUR)}} EUR** zuzüglich gesetzlicher Umsatzsteuer. Zuschläge: {{zuschlaege|Zuschläge, z. B. Nacht 25 %, Sonntag 50 %, Feiertag 100 %, Mehrarbeit ab 10. Std. 25 %}}.
(2) Grundlage sind die vom Entleiher bestätigten Stundennachweise (elektronische Zeiterfassung / Tätigkeitsnachweis). Nicht innerhalb von fünf Werktagen beanstandete Nachweise gelten als anerkannt.
(3) Abrechnung {{abrechnung|wöchentlich / monatlich}}; Zahlung ohne Abzug innerhalb von **{{zahlungsziel|Zahlungsziel in Tagen, z. B. 14}} Tagen** nach Rechnungszugang. Bei Verzug gelten § 288 Abs. 2 BGB (9 Prozentpunkte über Basiszins) und die Pauschale nach § 288 Abs. 5 BGB.
(4) Der Verleiher darf seine Forderungen aus diesem Vertrag an ein Finanzierungsinstitut abtreten (Factoring); der Entleiher wird über die Zahlstelle informiert.
(5) Die Vergütung wird angepasst, wenn sich die tariflichen Entgelte der Zeitarbeit, Branchenzuschläge oder gesetzliche Abgaben ändern; der Verleiher kündigt die Anpassung mit vierwöchiger Frist an.

## § 7 Übernahme, Vermittlungsprovision
Begründet der Entleiher mit einem überlassenen Arbeitnehmer während oder innerhalb von sechs Monaten nach der Überlassung ein Arbeitsverhältnis, zahlt er eine angemessene Vermittlungsvergütung von {{provision|Vermittlungsvergütung, z. B. 2 Bruttomonatsgehälter, abnehmend je Überlassungsmonat}} (§ 9 Abs. 1 Nr. 3 AÜG).

## § 8 Haftung
Der Verleiher haftet für die ordnungsgemäße Auswahl der Leiharbeitnehmer. Für Schäden, die Leiharbeitnehmer bei der Arbeit unter Weisung des Entleihers verursachen, haftet der Verleiher nicht; insoweit stellt der Entleiher den Verleiher frei. Die Haftung des Verleihers ist auf Vorsatz und grobe Fahrlässigkeit beschränkt, außer bei Verletzung von Leben, Körper, Gesundheit.

## § 9 Laufzeit, Kündigung
Dieser Rahmenvertrag beginnt am {{beginn|Beginn}} und läuft auf unbestimmte Zeit; er kann mit einer Frist von {{kuendigungsfrist|Kündigungsfrist, z. B. 4 Wochen zum Monatsende}} gekündigt werden. Einzelüberlassungen können mit einer Frist von {{frist_einzel|Frist für Einzelüberlassungen, z. B. 5 Arbeitstagen}} beendet werden. Das Recht zur außerordentlichen Kündigung bleibt unberührt.

""" + _SCHLUSS,
    },
    {
        "code": "KUNDE_WERKVERTRAG",
        "name": "Rahmenvertrag Logistikdienstleistungen – Werkvertrag mit Kunde（承揽框架合同·对客户）",
        "category": "group", "language": "de",
        "description": "Yuan Bo 与客户的承揽框架合同：按结果（卸柜、拣货、包装件数）交付和计价，指挥权完全在我方组长，客户不直接指挥工人；含劳动保护协调、最低工资承诺、分包规则。这是与派遣划清界限的关键文件，实际现场做法必须与合同一致。" + NOTE,
        "body": """# Rahmenvertrag über Logistikdienstleistungen (Werkvertrag)

""" + _PARTEIEN + """

## § 1 Gegenstand
(1) Der Auftragnehmer erbringt für den Auftraggeber eigenverantwortlich folgende Leistungen am Standort **{{einsatzort|Standort / Lager}}**: **{{leistungen|Leistungen, z. B. Entladen von Containern, Kommissionierung, Verpackung, Umlagerung}}**.
(2) Der konkrete Leistungsumfang (Menge, Termin, Qualitätsanforderungen) wird je Einzelauftrag in Textform (Abruf, E-Mail, System) festgelegt. Geschuldet ist der **Erfolg** (z. B. vollständig entladener und vereinnahmter Container, kommissionierter Auftrag ohne Fehler), nicht die Bereitstellung von Arbeitskraft.
(3) Dieser Vertrag ist **keine Arbeitnehmerüberlassung**. Der Auftraggeber hat gegenüber den Mitarbeitern des Auftragnehmers kein Weisungsrecht.

## § 2 Durchführung, Weisungsrecht, Ansprechpartner
(1) Der Auftragnehmer organisiert die Leistung selbst: Personalauswahl, Einteilung, Schichtplanung, Arbeitsanweisungen und Kontrolle obliegen ausschließlich seinem vor Ort anwesenden Vorarbeiter / Projektleiter. Benannter Ansprechpartner des Auftragnehmers: {{ansprechpartner_an|Ansprechpartner Auftragnehmer vor Ort}}.
(2) Der Auftraggeber erteilt fachliche Vorgaben zum Werk (was, bis wann, in welcher Qualität) ausschließlich gegenüber dem Ansprechpartner des Auftragnehmers. Benannter Ansprechpartner des Auftraggebers: {{ansprechpartner_ag|Ansprechpartner Auftraggeber}}.
(3) Der Auftragnehmer setzt eigene Arbeitsmittel ein ({{arbeitsmittel|eigene Arbeitsmittel, z. B. Arbeitskleidung, Scanner/App, Handwerkzeug}}); vom Auftraggeber gestellte Betriebsmittel (z. B. Flurförderzeuge, Rampen) werden gesondert vereinbart und gelten als beigestellt.
(4) Die Mitarbeiter des Auftragnehmers sind nicht in die Arbeitsorganisation des Auftraggebers eingegliedert; sie nehmen nicht an dessen Dienstplänen, Besprechungen oder Zeiterfassung als Betriebsangehörige teil. Die Zeiterfassung erfolgt über das System des Auftragnehmers.
(5) Der Auftragnehmer darf Nachunternehmer nur mit vorheriger Zustimmung des Auftraggebers einsetzen und haftet für sie wie für eigene Leistungen; er prüft deren Unbedenklichkeitsbescheinigungen.

## § 3 Vergütung
(1) Die Vergütung richtet sich nach dem Ergebnis: **{{preisliste|Preisliste, z. B. 20'-Container 180 EUR, 40'-Container 260 EUR, Kommissionierung 0,35 EUR/Pick, Verpackung 0,60 EUR/Karton}}**, jeweils netto zuzüglich Umsatzsteuer. Zuschläge für Nacht-, Sonntags- und Feiertagsarbeit sowie Eilaufträge: {{zuschlaege|Zuschläge}}.
(2) Mehraufwand durch vom Auftraggeber zu vertretende Umstände (Wartezeit auf Ware oder Container über 30 Minuten, fehlende Rampenverfügbarkeit, Sortierung nicht wie angemeldet) wird nach Aufwand mit {{wartezeit|Satz je Wartestunde (EUR)}} EUR je angefangener Stunde und Mitarbeiter vergütet, sofern der Auftragnehmer den Mehraufwand unverzüglich anzeigt.
(3) Abrechnung {{abrechnung|wöchentlich / monatlich}} auf Grundlage der vom Auftraggeber bestätigten Leistungsnachweise (Containerprotokoll mit Fotos, Mengenbestätigung im System); nicht innerhalb von fünf Werktagen beanstandete Nachweise gelten als anerkannt. Zahlung innerhalb von **{{zahlungsziel|Zahlungsziel in Tagen}} Tagen** nach Rechnungszugang; Verzug gemäß § 288 Abs. 2 und 5 BGB. Forderungen dürfen abgetreten werden.
(4) Der Auftragnehmer versichert, seinen Mitarbeitern mindestens den gesetzlichen Mindestlohn zu zahlen und stellt den Auftraggeber von Ansprüchen nach § 13 MiLoG frei; er legt auf Verlangen quartalsweise Unbedenklichkeitsbescheinigungen vor.

## § 4 Abnahme, Gewährleistung
(1) Die Leistung ist mit Bestätigung des Leistungsnachweises abgenommen; offensichtliche Mängel sind binnen zwei Werktagen, versteckte Mängel unverzüglich nach Entdeckung zu rügen.
(2) Bei Mängeln leistet der Auftragnehmer Nacherfüllung (Nacharbeit, Nachzählung, Neuverpackung). Schlägt sie fehl, gelten die gesetzlichen Rechte.

## § 5 Haftung, Versicherung
(1) Der Auftragnehmer haftet für Schäden an der ihm zur Bearbeitung übergebenen Ware bis **{{haftung_ware|Haftungsgrenze je Schadensfall (EUR), z. B. 25.000}} EUR** je Schadensfall, höchstens {{haftung_jahr|Haftungsgrenze je Vertragsjahr (EUR)}} EUR je Vertragsjahr, soweit der Schaden nicht vorsätzlich oder grob fahrlässig verursacht wurde. Für Schäden am Transportmittel oder an Einrichtungen des Auftraggebers gelten die gesetzlichen Regeln.
(2) Der Auftragnehmer unterhält eine Betriebshaftpflichtversicherung mit einer Deckungssumme von mindestens {{deckungssumme|Deckungssumme (EUR)}} EUR und weist sie auf Verlangen nach.
(3) Verlust- und Beschädigungsansprüche sind in Textform geltend zu machen; die Verjährung richtet sich nach den gesetzlichen Vorschriften.

## § 6 Arbeitsschutz, Zusammenarbeit
Die Parteien stimmen die Maßnahmen des Arbeitsschutzes am Standort ab (§ 8 ArbSchG): Der Auftraggeber informiert über standortspezifische Gefährdungen, Verkehrswege, Notfallorganisation und stellt die Sicherheit der beigestellten Betriebsmittel sicher; der Auftragnehmer unterweist seine Mitarbeiter, stellt persönliche Schutzausrüstung und benennt einen Sicherheitsverantwortlichen vor Ort. Für begaste Container gilt die Vorgehensweise des Auftragnehmers (Freimessung / Lüftung) vor dem Öffnen.

## § 7 Laufzeit, Kündigung, Änderungen
Dieser Rahmenvertrag beginnt am {{beginn|Beginn}} und läuft auf unbestimmte Zeit; Kündigungsfrist {{kuendigungsfrist|Kündigungsfrist, z. B. 3 Monate zum Monatsende}}. Die Preise werden jährlich überprüft; bei Änderung des gesetzlichen Mindestlohns oder tariflicher Löhne kann der Auftragnehmer eine entsprechende Anpassung mit vierwöchiger Frist verlangen.

""" + _SCHLUSS,
    },
    {
        "code": "KUNDE_DIENSTVERTRAG_SERVICE",
        "name": "Dienstleistungsvertrag After-Sales / Reparaturservice（售后维修服务合同·对客户）",
        "category": "group", "language": "de",
        "description": "CDW Projekt 与客户的售后维修服务合同：服务范围、响应时间（SLA）、小时费率和备件计价、保修、数据保护。服务由我方组织和指挥。" + NOTE,
        "body": """# Dienstleistungsvertrag über After-Sales- und Reparaturservice

""" + _PARTEIEN + """

## § 1 Leistungen
(1) Der Auftragnehmer erbringt für Produkte des Auftraggebers ({{produkte|Produkte / Produktgruppen}}) folgende Leistungen: **{{leistungen|Leistungen, z. B. Eingangsprüfung, Fehlerdiagnose, Reparatur, Austausch von Komponenten, Funktionstest, Aufbereitung, Rückversand}}**. Ort der Leistung: {{leistungsort|Werkstatt des Auftragnehmers / beim Endkunden}}.
(2) Der Auftragnehmer erbringt die Leistungen mit eigenem, fachlich geeignetem Personal unter eigener Leitung; er ist in der Organisation frei. Der Auftraggeber stellt technische Unterlagen, Prüfvorgaben und – soweit vereinbart – Ersatzteile und Spezialwerkzeuge zur Verfügung.

## § 2 Service-Level
(1) Reaktionszeit (Bestätigung des Auftrags): {{reaktionszeit|Reaktionszeit, z. B. 1 Werktag}}; Bearbeitungszeit ab Wareneingang: {{bearbeitungszeit|Bearbeitungszeit, z. B. 5 Werktage}}; Servicezeiten: {{servicezeiten|Servicezeiten}}.
(2) Der Auftragnehmer berichtet {{berichtsrhythmus|Berichtsrhythmus, z. B. wöchentlich}} über Auftragsstatus, Durchlaufzeiten, Fehlerbilder und Ersatzteilverbrauch.
(3) Werden die Service-Level in einem Monat um mehr als {{sla_toleranz|Toleranz in %}} % unterschritten, vereinbaren die Parteien Abhilfemaßnahmen; weitergehende Rechte bleiben unberührt.

## § 3 Vergütung
(1) Arbeitszeit: **{{stundensatz|Stundensatz netto (EUR)}} EUR** je Stunde, abgerechnet im 15-Minuten-Takt; alternativ Pauschalen je Reparaturkategorie: {{pauschalen|Pauschalen (optional)}}.
(2) Ersatzteile und Material werden zum Einkaufspreis zuzüglich {{materialaufschlag|Materialaufschlag in %}} % Handling weiterberechnet, soweit nicht vom Auftraggeber beigestellt. Versand und Verpackung nach Aufwand.
(3) Nicht reparable Geräte: Diagnosepauschale {{diagnosepauschale|Diagnosepauschale (EUR)}} EUR. Entsorgung nur nach Freigabe des Auftraggebers und nach ElektroG.
(4) Abrechnung monatlich mit Einzelnachweis je Auftrag; Zahlung innerhalb von **{{zahlungsziel|Zahlungsziel in Tagen}} Tagen**; Verzug gemäß § 288 Abs. 2 und 5 BGB. Forderungen dürfen abgetreten werden.

## § 4 Gewährleistung, Haftung
(1) Der Auftragnehmer gewährleistet die fachgerechte Ausführung der Reparatur für {{gewaehrleistung|Gewährleistungsfrist auf die Reparaturleistung, z. B. 6 Monate}} ab Rückgabe; ausgenommen sind Mängel, die auf beigestellten Teilen, Vorgaben des Auftraggebers oder Fehlbedienung beruhen.
(2) Die Haftung des Auftragnehmers für Schäden an den übergebenen Geräten ist je Gerät auf dessen Zeitwert, höchstens {{haftung_geraet|Haftungsgrenze je Gerät (EUR)}} EUR, und insgesamt auf {{haftung_jahr|Haftungsgrenze je Vertragsjahr (EUR)}} EUR je Vertragsjahr begrenzt, außer bei Vorsatz, grober Fahrlässigkeit oder Personenschäden. Der Auftragnehmer unterhält eine Betriebshaftpflichtversicherung.
(3) Der Auftraggeber stellt sicher, dass auf übergebenen Geräten keine personenbezogenen Daten Dritter verbleiben oder er die Verarbeitung durch Auftragsverarbeitungsvertrag (Art. 28 DSGVO) regelt.

## § 5 Mitarbeiter, Mindestlohn, Nachunternehmer
Der Auftragnehmer zahlt seinen Mitarbeitern mindestens den gesetzlichen Mindestlohn und stellt den Auftraggeber insoweit frei. Nachunternehmer nur mit Zustimmung des Auftraggebers. Die Mitarbeiter des Auftragnehmers unterliegen nicht den Weisungen des Auftraggebers.

## § 6 Laufzeit
Beginn am {{beginn|Beginn}}, unbestimmte Laufzeit, Kündigungsfrist {{kuendigungsfrist|Kündigungsfrist}}. Preise werden jährlich überprüft.

""" + _SCHLUSS,
    },
    {
        "code": "KONZERN_AUE",
        "name": "Konzerninterner Arbeitnehmerüberlassungs-Rahmenvertrag（集团内派遣框架协议）",
        "category": "group", "language": "de",
        "description": "Rental 579（出借方，有派遣许可）向 Yuan Bo / CDW 出借员工的框架协议，含成本加成定价。集团内例外（§ 1 Abs. 3 Nr. 2 AÜG）只适用于不是为了出借而雇用的员工，因此集团内出借也走许可和书面协议。" + NOTE,
        "body": """# Konzerninterner Rahmenvertrag über Arbeitnehmerüberlassung

""" + _PARTEIEN + """

## § 1 Gegenstand
(1) Beide Gesellschaften gehören demselben Konzern (§ 18 AktG). Der Verleiher überlässt dem Entleiher bei Bedarf eigene Arbeitnehmer zur Arbeitsleistung in den Projekten des Entleihers. **Die Parteien bezeichnen die Überlassung ausdrücklich als Arbeitnehmerüberlassung (§ 1 Abs. 1 Satz 5 AÜG).** Der Verleiher besitzt die Erlaubnis nach § 1 AÜG ({{entity.aueg_permit}}); auf das Konzernprivileg des § 1 Abs. 3 Nr. 2 AÜG wird nicht abgestellt.
(2) Vor jeder Überlassung werden die Person des Arbeitnehmers, das Projekt (Arbeitspaket), Einsatzort, voraussichtliche Dauer und Tätigkeit in Textform festgehalten (§ 1 Abs. 1 Satz 6 AÜG); die Dokumentation erfolgt im gemeinsamen Personalsystem (Einsatzplanung / 驻场编制).

## § 2 Einsatz beim Entleiher
(1) Der Entleiher übt das arbeitsbezogene Weisungsrecht aus und ist für den Arbeitsschutz am Einsatzort verantwortlich (§ 11 Abs. 6 AÜG). Setzt der Entleiher die Arbeitnehmer im Rahmen eigener Werkverträge bei seinen Kunden ein, bleibt der Entleiher deren alleiniger Weisungsgeber; eine Weiterüberlassung an den Kunden findet nicht statt.
(2) Höchstüberlassungsdauer 18 Monate und Equal Pay nach neun Monaten (§§ 1 Abs. 1b, 8 Abs. 4 AÜG) gelten auch konzernintern. Das Personalsystem überwacht die Fristen; der Entleiher teilt dem Verleiher die Vergütung vergleichbarer eigener Arbeitnehmer mit.
(3) Die Arbeitnehmer bleiben Arbeitnehmer des Verleihers; Lohn, Sozialversicherung, Lohnsteuer, Sofortmeldungen und Arbeitsmedizin liegen beim Verleiher. Arbeitsunfälle meldet der Entleiher unverzüglich.

## § 3 Verrechnung (Fremdvergleich)
(1) Der Entleiher vergütet je geleisteter und im Personalsystem bestätigter Arbeitsstunde die **Vollkosten des Verleihers zuzüglich eines Gewinnaufschlags von {{aufschlag|Aufschlag in %, z. B. 5}} %**. Vollkosten sind: Bruttolohn einschließlich Zuschlägen, Arbeitgeberanteile zur Sozialversicherung, Umlagen, anteilige Kosten für Urlaub und Entgeltfortzahlung sowie Berufsgenossenschaft; die Kostensätze werden jährlich aus der Lohnbuchhaltung abgeleitet und als Anlage festgehalten.
(2) Die Abrechnung erfolgt monatlich auf Grundlage der automatisch erzeugten Konzernverrechnung (Stundenaufstellung je Arbeitnehmer) zuzüglich gesetzlicher Umsatzsteuer, soweit kein umsatzsteuerliches Organschaftsverhältnis besteht. Zahlungsziel 14 Tage.
(3) Die Parteien dokumentieren die Preisbildung so, dass sie einem Vergleich mit Konditionen unter fremden Dritten standhält; Änderungen des Aufschlags werden schriftlich festgehalten.

## § 4 Laufzeit
Beginn am {{beginn|Beginn}}, unbestimmte Laufzeit, Kündigungsfrist drei Monate zum Monatsende. Laufende Einsätze enden spätestens mit Ablauf der Kündigungsfrist.

""" + _SCHLUSS,
    },
    {
        "code": "KONZERN_DIENSTLEISTUNG",
        "name": "Konzerndienstleistungsvertrag – Shared Services（集团共享服务协议）",
        "category": "group", "language": "de",
        "description": "提供行政、人事、财务准备、IT 系统的集团公司向其他公司收取服务费（成本加成），作为月度内部结算和税务上的依据。" + NOTE,
        "body": """# Konzerndienstleistungsvertrag (Shared Services)

""" + _PARTEIEN + """

## § 1 Leistungen
Der Dienstleister erbringt für die Gesellschaft folgende zentrale Dienstleistungen:
(a) Personalverwaltung: Rekrutierung, Vertragsverwaltung, Zeiterfassung, Vorbereitung der Lohnabrechnung, Schulungs- und Arbeitsschutzorganisation;
(b) Finanz- und Rechnungswesen: Fakturierung, Forderungsmanagement, Kassenführung, Vorbereitung der Buchhaltung für den Steuerberater, Controlling;
(c) Verwaltung: Einkauf, Fuhrpark- und Versicherungsverwaltung, Behörden- und Berufsgenossenschaftskorrespondenz, Compliance-Überwachung;
(d) IT: Bereitstellung und Betrieb des Personal- und Lagerverwaltungssystems einschließlich Lizenzen, Support und Datensicherung.
{{weitere_leistungen|Weitere Leistungen (optional)}}

## § 2 Vergütung (Kostenaufschlagsmethode)
(1) Die Gesellschaft zahlt eine monatliche Pauschale von **{{monatspauschale|Monatspauschale netto (EUR)}} EUR** zuzüglich gesetzlicher Umsatzsteuer, soweit kein umsatzsteuerliches Organschaftsverhältnis besteht.
(2) Die Pauschale beruht auf den voraussichtlichen Kosten des Dienstleisters für die Leistungen nach § 1 (Personal-, Sach-, IT-Kosten), verteilt auf die Konzerngesellschaften nach dem Schlüssel {{schluessel|Verteilungsschlüssel, z. B. Anzahl Mitarbeiter / Umsatz}}, zuzüglich eines Gewinnaufschlags von {{aufschlag|Aufschlag in %, z. B. 5}} %. Die Berechnung ist als Anlage beigefügt und wird jährlich überprüft; Abweichungen von mehr als 10 % werden angepasst.
(3) Rechnungsstellung monatlich; Zahlungsziel 14 Tage.

## § 3 Datenschutz, Vertraulichkeit
Soweit der Dienstleister personenbezogene Daten im Auftrag der Gesellschaft verarbeitet, schließen die Parteien einen Auftragsverarbeitungsvertrag nach Art. 28 DSGVO (Anlage). Beide Parteien behandeln Geschäftsgeheimnisse vertraulich.

## § 4 Haftung
Der Dienstleister haftet für Vorsatz und grobe Fahrlässigkeit; bei leichter Fahrlässigkeit nur für die Verletzung wesentlicher Vertragspflichten, begrenzt auf den vorhersehbaren, vertragstypischen Schaden. Die Verantwortung der Geschäftsführung der Gesellschaft für ihre gesetzlichen Pflichten bleibt unberührt.

## § 5 Laufzeit
Beginn am {{beginn|Beginn}}, unbestimmte Laufzeit, Kündigungsfrist sechs Monate zum Jahresende.

""" + _SCHLUSS,
    },
    {
        "code": "KONZERN_FAHRZEUGMIETE",
        "name": "Rahmenmietvertrag Fahrzeuge（车辆租赁框架合同）",
        "category": "group", "language": "de",
        "description": "Rental 579 向集团公司或外部客户出租车辆（面包车、叉车等）的框架合同：月租、保险和自负额、损坏、驾驶人范围、交接记录。" + NOTE,
        "body": """# Rahmenmietvertrag über Fahrzeuge

""" + _PARTEIEN + """

## § 1 Mietgegenstand
Der Vermieter überlässt dem Mieter die in der jeweiligen Übergabeanlage bezeichneten Fahrzeuge ({{fahrzeugart|Fahrzeugart, z. B. Transporter 3,5 t, Gabelstapler}}) zum vereinbarten Gebrauch. Übergabe und Rückgabe werden mit Protokoll (Kilometerstand / Betriebsstunden, Kraftstoff, Schäden, Fotos) dokumentiert.

## § 2 Mietzins
(1) Mietzins je Fahrzeug und Monat: **{{miete|Monatsmiete netto (EUR)}} EUR** zuzüglich Umsatzsteuer; Freikilometer {{freikm|Freikilometer je Monat}} km, darüber {{mehrkm|Mehrkilometer (EUR/km)}} EUR/km. Kurzzeitmiete: {{tagesmiete|Tagesmiete (EUR, optional)}}.
(2) Im Mietzins enthalten: Haftpflicht- und Vollkaskoversicherung mit Selbstbeteiligung von {{selbstbeteiligung|Selbstbeteiligung (EUR)}} EUR je Schadensfall, Hauptuntersuchung, Wartung nach Herstellervorgabe. Nicht enthalten: Kraftstoff, Reinigung, Reifenwechsel durch Mieterverschulden, Maut, Bußgelder.
(3) Bei Vermietung an verbundene Unternehmen entspricht der Mietzins dem ortsüblichen Marktpreis; die Herleitung (Angebote Dritter / Listenpreise) wird als Anlage festgehalten.

## § 3 Pflichten des Mieters
(1) Der Mieter setzt nur Fahrer mit gültiger Fahrerlaubnis bzw. Staplerschein ein und führt die Führerscheinkontrolle und Unterweisung durch; er benennt den Fahrerkreis.
(2) Der Mieter behandelt die Fahrzeuge pfleglich, meldet Schäden und Unfälle unverzüglich, veranlasst keine Reparaturen ohne Zustimmung des Vermieters und haftet für Schäden bis zur Höhe der Selbstbeteiligung, bei Vorsatz oder grober Fahrlässigkeit unbegrenzt.
(3) Bußgelder und Gebühren, die während der Mietzeit entstehen, trägt der Mieter; der Vermieter benennt den Fahrer gegenüber der Behörde.
(4) Wird ein Fahrzeug Mitarbeitern des Mieters auch zur privaten Nutzung überlassen, ist der Mieter für die lohnsteuerliche Behandlung (1 %-Regelung / Fahrtenbuch) verantwortlich.

## § 4 Laufzeit, Rückgabe
Mindestmietdauer je Fahrzeug {{mindestmiete|Mindestmietdauer, z. B. 3 Monate}}, danach monatlich kündbar mit einer Frist von {{kuendigungsfrist|Kündigungsfrist, z. B. 4 Wochen}}. Rückgabe vollgetankt und gereinigt am Standort des Vermieters.

""" + _SCHLUSS,
    },
    {
        "code": "KONZERN_VERBUNDAUSBILDUNG",
        "name": "Vereinbarung über Verbundausbildung（合作培训协议）",
        "category": "group", "language": "de",
        "description": "培训企业（签培训合同并在 IHK 登记的公司）与合作企业（集团内另一家公司或客户）约定学徒的部分培训阶段在合作企业完成：阶段、时长、带教人、费用、保险、指挥权。" + NOTE,
        "body": """# Vereinbarung über Verbundausbildung

""" + _PARTEIEN + """

## § 1 Gegenstand
(1) Der Stammbetrieb bildet {{azubi|Name des/der Auszubildenden}} im Ausbildungsberuf **{{beruf|Ausbildungsberuf, z. B. Fachkraft für Lagerlogistik}}** aus (Ausbildungsvertrag vom {{vertragsdatum|Datum des Ausbildungsvertrags}}, eingetragen bei der IHK {{ihk|zuständige IHK}}). Der Stammbetrieb bleibt Ausbildender im Sinne des BBiG; der Berufsausbildungsvertrag wird durch diese Vereinbarung nicht berührt.
(2) Der Partnerbetrieb übernimmt die Vermittlung folgender Ausbildungsinhalte, die der Stammbetrieb nicht oder nicht vollständig vermitteln kann: **{{inhalte|Ausbildungsinhalte lt. Ausbildungsrahmenplan, z. B. Wareneingang mit Lagerverwaltungssystem, Kommissionierung, Versand}}** im Zeitraum {{zeitraum|Zeitraum / Dauer der Abschnitte}}.

## § 2 Durchführung
(1) Der Partnerbetrieb benennt als verantwortliche Ausbildungsperson {{ausbilder_partner|Ausbilder/in im Partnerbetrieb (Qualifikation)}}; der Stammbetrieb benennt {{ausbilder_stamm|Ausbilder/in im Stammbetrieb}} als Ansprechpartner. Beide stimmen den betrieblichen Ausbildungsplan ab.
(2) Während der Abschnitte im Partnerbetrieb übt dieser das ausbildungsbezogene Weisungsrecht aus; die Ausbildung steht im Vordergrund, ausbildungsfremde Tätigkeiten werden nicht übertragen (§ 14 BBiG). Die Arbeitszeit richtet sich nach dem Ausbildungsvertrag; das Jugendarbeitsschutzgesetz ist zu beachten.
(3) Der Partnerbetrieb unterweist im Arbeitsschutz, stellt den Arbeitsplatz sicher ein und bestätigt die Ausbildungsnachweise (Berichtsheft) für seine Abschnitte.
(4) Berufsschulzeiten, Urlaub, Krankheit und Prüfungen werden vom Stammbetrieb verwaltet; der Partnerbetrieb meldet Fehlzeiten unverzüglich.

## § 3 Kosten
Die Ausbildungsvergütung, Sozialversicherung und Prüfungsgebühren trägt der Stammbetrieb. {{kosten|Kostenregelung, z. B. „Der Partnerbetrieb erhält keine Vergütung“ oder „Der Stammbetrieb erstattet dem Partnerbetrieb pauschal … EUR je Ausbildungsmonat“}}. Zwischen verbundenen Unternehmen wird die Kostenregelung dokumentiert.

## § 4 Versicherung, Haftung
Der/Die Auszubildende bleibt über den Stammbetrieb gesetzlich unfallversichert; der Partnerbetrieb meldet Unfälle sofort. Für Schäden, die der/die Auszubildende im Partnerbetrieb verursacht, gelten die Grundsätze der Arbeitnehmerhaftung; der Partnerbetrieb stellt den Stammbetrieb von Ansprüchen Dritter frei, soweit der Schaden auf unzureichender Unterweisung oder Aufsicht im Partnerbetrieb beruht.

## § 5 Laufzeit
Diese Vereinbarung gilt für die Dauer der in § 1 genannten Abschnitte und endet spätestens mit dem Ausbildungsverhältnis. Beide Parteien können sie aus wichtigem Grund kündigen; die zuständige IHK wird über Beginn und Beendigung informiert.

""" + _SCHLUSS,
    },
    {
        "code": "KONZERN_RICHTLINIE",
        "name": "Konzernrichtlinie Vertragsmodelle, Abgrenzung und Zeichnungsbefugnisse（集团内部准则）",
        "category": "group", "language": "de",
        "description": "内部文件：哪家公司签哪类合同、派遣与承揽怎么划分、现场怎么做、谁有签字权、内部结算规则。给管理层、运营和现场负责人。生成时「我方公司」选集团主导公司，对方可不选。" + NOTE,
        "body": """# Konzernrichtlinie: Vertragsmodelle, Abgrenzung und Zeichnungsbefugnisse

Gültig ab {{gueltig_ab|Gültig ab}} für alle Gesellschaften der Gruppe. Herausgeber: {{entity.name}}, Geschäftsführung {{entity.representative}}.

## 1. Zuordnung der Vertragsmodelle
| Gesellschaft | Geschäftsmodell | Darf abschließen | Darf nicht |
|---|---|---|---|
| Yuan Bo GmbH | Projektgeschäft: Werk- und Dienstleistungen in Kundenlagern (Container, Kommissionierung, Verpackung) unter eigener Leitung | Werkverträge / Dienstleistungsrahmenverträge mit Kunden; Einzelaufträge | Arbeitnehmerüberlassung an Kunden (keine Erlaubnis) |
| Rental 579 GmbH | Arbeitnehmerüberlassung (Erlaubnis nach § 1 AÜG) und Fahrzeugvermietung | AÜ-Rahmen- und Einzelüberlassungsverträge mit Kunden und Konzerngesellschaften; Fahrzeugmietverträge | Werkverträge, bei denen Rental-Mitarbeiter von Kunden angewiesen werden, ohne AÜ-Kennzeichnung |
| CDW Projekt GmbH | After-Sales- und Reparaturservice (Dienstverträge); künftig Ausbildungsbetrieb | Dienstleistungsverträge mit Kunden; Ausbildungsverträge; Verbundausbildungsvereinbarungen | Arbeitnehmerüberlassung |

Jeder Kundenvertrag wird im Personalsystem (客户合同与工作包) der zuständigen Gesellschaft und dem Vertragsmodell zugeordnet; das System verweigert ein nicht passendes Modell.

## 2. Abgrenzung Werkvertrag / Arbeitnehmerüberlassung (Yuan Bo)
Ein Einsatz ist nur dann Werk- oder Dienstleistung, wenn **alle** folgenden Punkte in der Praxis eingehalten werden:
1. Der Vorarbeiter von Yuan Bo teilt die Mitarbeiter ein, erteilt Arbeitsanweisungen und kontrolliert; Kundenpersonal weist Mitarbeiter nicht an. Fachliche Vorgaben des Kunden gehen nur an den Vorarbeiter.
2. Geschuldet und abgerechnet wird ein Ergebnis (Container, Picks, Kartons), nicht Anwesenheitsstunden. Stundensätze nur für dokumentierte Wartezeiten.
3. Eigene Zeiterfassung, eigene Arbeitskleidung und Ausweise, eigene Kommunikationswege; keine Einbindung in Dienstpläne des Kunden.
4. Mehrbedarf wird als Einzelauftrag bestätigt, nicht als „zusätzliche Leute für morgen“.
5. Mängel werden nachgearbeitet (Gewährleistung), nicht durch Stundenabzug geregelt.
Lässt sich ein Einsatz so nicht organisieren (der Kunde will Mitarbeiter selbst einteilen), wird er **ausschließlich über Rental 579 als Arbeitnehmerüberlassung** abgewickelt. Eine „Vorratserlaubnis“ als Absicherung eines Scheinwerkvertrags ist seit 2017 wirkungslos (§ 1 Abs. 1 Satz 5, § 9 Abs. 1 Nr. 1a AÜG).

## 3. Konzerninterner Personaleinsatz
Mitarbeiter einer Gesellschaft arbeiten in Projekten einer anderen Gesellschaft nur über den konzerninternen AÜ-Rahmenvertrag mit Rental 579 als Verleiher. Vor Einsatzbeginn: Zuordnung im System (驻场编制), Textform-Konkretisierung. Fristen 9 / 18 Monate werden vom System überwacht; monatliche Verrechnung zu Vollkosten plus {{aufschlag|Aufschlag in %}} %.

## 4. Shared Services
{{shared_services_gesellschaft|Gesellschaft, die Verwaltung / Personal / Finanzen / IT erbringt}} erbringt zentrale Dienstleistungen auf Grundlage des Konzerndienstleistungsvertrags; monatliche Pauschale nach Kostenaufschlagsmethode, jährliche Überprüfung mit dem Steuerberater.

## 5. Zeichnungsbefugnisse
| Vorgang | Zeichnung |
|---|---|
| Kundenrahmenverträge, Preisänderungen, Konzernverträge | Geschäftsführung der betroffenen Gesellschaft (Vier-Augen-Prinzip mit {{zweite_unterschrift|zweite Unterschrift, z. B. kaufmännische Leitung}}) |
| Einzelaufträge / Einzelüberlassungen im Rahmen bestehender Rahmenverträge | {{einzelauftrag_zeichnung|Zeichnungsberechtigte, z. B. Projektleitung / Disposition}} |
| Arbeitsverträge, Kündigungen, Abmahnungen | Geschäftsführung oder bevollmächtigte Personalleitung; Lohnänderungen nur über den Freigabeprozess im System |
| Zahlungen über {{zahlungsgrenze|Betrag (EUR)}} EUR, Kredite, Factoring, Versicherungen | Geschäftsführung, zwei Unterschriften |
| Behördenkorrespondenz (Zoll, DRV, Finanzamt, Arbeitsagentur) | nur Geschäftsführung bzw. beauftragte Berater; Mitarbeiter verweisen an die Verwaltung |

## 6. Verstöße
Verstöße gegen Abschnitt 2 und 3 gefährden die Erlaubnis und können zur Fiktion von Arbeitsverhältnissen mit dem Kunden, Bußgeldern und Nachzahlungen führen. Jeder Mitarbeiter meldet Abweichungen an die Verwaltung; die Meldung über die interne Meldestelle ist geschützt.

{{entity.name}}, den {{today}}

______________________________
Geschäftsführung""",
    },
]
