"""运营 / 合规文书模板：把操作手册里提到的信函和表格做成可生成的模板。

· 对客户 / 税务局的（类别 group，在「集团 › 合同模板」里选我方公司和对方生成）：临时加量任务单、催款函、停工 / 罢工通知、
  保理应收账款转让通知、税款延期申请。
· 对员工的（HR 类别，在人事档案 › 生成文书里生成）：短期用工申报表、Minijob 人员问卷（含养老免缴申请）、
  安全培训签收、工资晚发通知、企业医生体检邀约。

⚠ Muster：正式使用前请劳动法律师 / 税务师审核一次。占位符同其他模板：{{entity.*}} 我方公司，{{counterparty.*}} 对方，
{{employee.*}} 员工，{{company.*}} 公司（HR 模板），{{key|标签}} 生成时填写。"""

NOTE = "Muster – vor Verwendung rechtlich prüfen lassen（示例文本，使用前请顾问审核）。"

_BRIEFKOPF = """**{{entity.name}}** · {{entity.address}}

{{counterparty.name}}
{{counterparty.address}}

{{ort|Ort}}, den {{today}}
"""

TEMPLATES = [
    # ── 对客户 ────────────────────────────────────────────────────────────────
    {
        "code": "KUNDE_ZUSATZAUFTRAG",
        "name": "Zusatzauftrag zum Rahmenvertrag（临时加量任务单·对客户）",
        "category": "group", "language": "de",
        "description": "客户临时加柜、加量时的书面任务单：按件 / 按柜计价、交付时间、指挥权仍在我方组长——这是承揽不变成派遣的关键证据。" + NOTE,
        "body": """# Zusatzauftrag Nr. {{auftrag_nr|Auftragsnummer}} zum Rahmenvertrag {{rahmenvertrag_nr|Nummer des Rahmenvertrags}}

""" + _BRIEFKOPF + """
## 1. Leistung
Der Auftragnehmer {{entity.name}} erbringt für den Auftraggeber {{counterparty.name}} folgende zusätzliche Leistung als **Werkleistung** (eigenverantwortliche Organisation und Weisung durch unseren Teamleiter):
{{leistung|Beschreibung der Leistung, z. B. Entladung von 4 × 40' HC, Palettierung und Einlagerung}}

## 2. Menge, Preis, Zeit
| Position | Menge | Einheit | Preis je Einheit | Summe |
|---|---|---|---|---|
| {{leistung_kurz|Kurzbezeichnung}} | {{menge|Menge}} | {{einheit|Einheit (Container / Palette / Karton / Stück)}} | {{preis|Preis je Einheit in EUR netto}} | {{summe|Gesamtsumme netto}} |

Ausführung: vom {{von|Beginn (Datum)}} bis {{bis|Ende (Datum)}} am Standort {{standort|Lager / Adresse}}. Alle Preise zzgl. gesetzlicher Umsatzsteuer.
Vom Auftraggeber zu vertretende Wartezeiten (z. B. Container nicht bereitgestellt) werden mit {{wartezeit|Wartezeitsatz EUR / Stunde}} EUR je angefangene Stunde vergütet und am selben Tag in Textform angezeigt.

## 3. Durchführung
(1) Die Arbeitnehmer des Auftragnehmers unterstehen ausschließlich den Weisungen des Teamleiters des Auftragnehmers; Anforderungen des Auftraggebers richten sich an den Teamleiter.
(2) Der Auftragnehmer setzt eigene Zeiterfassung, Kennzeichnung und Arbeitskleidung ein. Eine Eingliederung in den Betrieb des Auftraggebers findet nicht statt.
(3) Mängel werden nachgebessert (Nacharbeit), nicht nach Stunden abgezogen. Die Abnahme erfolgt durch Gegenzeichnung des Leistungsnachweises.
(4) Es gelten im Übrigen die Regelungen des Rahmenvertrages {{rahmenvertrag_nr}}.

{{besondere_vereinbarungen|Besondere Vereinbarungen (optional)}}

______________________________          ______________________________
{{entity.name}}                                        {{counterparty.name}}
""",
    },
    {
        "code": "KUNDE_MAHNUNG",
        "name": "Zahlungserinnerung / Mahnung（催款函·对客户）",
        "category": "group", "language": "de",
        "description": "逾期发票的催款函：第 1 次友好提醒、第 2 / 3 次正式催告，含 § 288 BGB 迟延利息（B2B 基准利率 + 9 个百分点）和 40 € 催收费。" + NOTE,
        "body": """# {{stufe|Betreff: Zahlungserinnerung / 1. Mahnung / 2. Mahnung / Letzte Mahnung vor gerichtlichem Mahnverfahren}}

""" + _BRIEFKOPF + """
Sehr geehrte Damen und Herren,

für unsere Leistungen haben wir Ihnen folgende Rechnung gestellt, die trotz Fälligkeit bis heute nicht ausgeglichen ist:

| Rechnungsnummer | Rechnungsdatum | fällig seit | offener Betrag |
|---|---|---|---|
| {{rechnungsnummer|Rechnungsnummer}} | {{rechnungsdatum|Rechnungsdatum}} | {{faellig|Fälligkeitsdatum}} | {{betrag|Offener Betrag EUR brutto}} EUR |

Wir bitten Sie, den offenen Betrag bis spätestens **{{frist|Neue Zahlungsfrist (Datum)}}** auf unser Konto zu überweisen:
{{entity.bank}} · IBAN {{entity.iban}} · BIC {{entity.bic}} · Verwendungszweck: {{rechnungsnummer}}

Sie befinden sich seit dem {{faellig}} in Verzug (§ 286 Abs. 3 BGB). Wir machen daher Verzugszinsen in Höhe von 9 Prozentpunkten über dem Basiszinssatz (§ 288 Abs. 2 BGB) sowie die Verzugspauschale von 40,00 EUR (§ 288 Abs. 5 BGB) geltend: {{zinsen|Verzugszinsen und Pauschale bisher EUR (oder „werden mit der nächsten Rechnung berechnet“)}}.
{{hinweis|Optional: Hinweis auf Leistungszurückbehaltung (§ 320 BGB) / gerichtliches Mahnverfahren / Übergabe an Inkasso bei fruchtlosem Fristablauf}}

Sollte sich Ihre Zahlung mit diesem Schreiben überschnitten haben, betrachten Sie es bitte als gegenstandslos. Für Rückfragen steht Ihnen {{ansprechpartner|Ansprechpartner/in, Telefon, E-Mail}} zur Verfügung.

Mit freundlichen Grüßen

{{entity.representative}}
{{entity.name}}
""",
    },
    {
        "code": "KUNDE_STOERUNGSANZEIGE",
        "name": "Anzeige einer Leistungsstörung – Streik / höhere Gewalt（停工 · 罢工 · 不可抗力通知·对客户）",
        "category": "group", "language": "de",
        "description": "工人罢工、客户现场被罢工、天气 / 交通等不可抗力时，当天书面通知客户：事件、影响、我方措施、免责依据（合同不可抗力条款；派遣：§ 11 Abs. 5 AÜG 派遣员工可拒绝进入被罢工企业）。" + NOTE,
        "body": """# Anzeige einer Leistungsstörung

""" + _BRIEFKOPF + """
Sehr geehrte Damen und Herren,

hiermit zeigen wir Ihnen gemäß {{vertragsgrundlage|Vertragsgrundlage, z. B. § 9 des Rahmenvertrages Nr. …}} unverzüglich folgende Störung an:

| | |
|---|---|
| Ereignis | {{ereignis|Art des Ereignisses, z. B. Arbeitskampf in Ihrem Betrieb / Arbeitsniederlegung unserer Mitarbeiter / Unwetter / Verkehrssperrung}} |
| Beginn | {{beginn|Datum und Uhrzeit}} |
| Voraussichtliche Dauer | {{dauer|Voraussichtliche Dauer}} |
| Betroffene Leistungen / Standorte | {{betroffen|Betroffene Leistungen und Standorte}} |

**Unsere Maßnahmen:** {{massnahmen|Ergriffene und geplante Maßnahmen, z. B. Ersatzpersonal aus anderem Standort ab …, Priorisierung der Container …, tägliche Lageinformation um … Uhr}}

{{rechtlicher_hinweis|Rechtlicher Hinweis (anpassen): Bei Arbeitskampf in Ihrem Betrieb sind unsere Leiharbeitnehmer nicht verpflichtet, dort tätig zu werden (§ 11 Abs. 5 AÜG); wir werden sie auf Wunsch anderweitig einsetzen. / Bei höherer Gewalt ruhen die beiderseitigen Leistungspflichten für die Dauer des Ereignisses; Verzugsfolgen treten nicht ein.}}

Wir informieren Sie unaufgefordert über jede Änderung der Lage. Ihr Ansprechpartner: {{ansprechpartner|Name, Telefon, E-Mail}}.

Mit freundlichen Grüßen

{{entity.representative}}
{{entity.name}}
""",
    },
    {
        "code": "KUNDE_ABTRETUNGSANZEIGE",
        "name": "Abtretungsanzeige – Factoring（应收账款转让通知·对客户）",
        "category": "group", "language": "de",
        "description": "公开保理时通知客户：应收账款已转让给保理公司，只能付给保理公司才有清偿效力（§§ 398, 407 BGB）。" + NOTE,
        "body": """# Abtretungsanzeige

""" + _BRIEFKOPF + """
Sehr geehrte Damen und Herren,

wir teilen Ihnen mit, dass wir unsere sämtlichen gegenwärtigen und künftigen Forderungen aus Lieferungen und Leistungen gegen Sie ab dem **{{ab_datum|Datum, ab dem die Abtretung gilt}}** im Rahmen eines Factoring-Vertrages an

**{{factor_name|Name der Factoring-Gesellschaft}}**, {{factor_adresse|Anschrift der Factoring-Gesellschaft}}

abgetreten haben (§ 398 BGB). Zahlungen auf diese Forderungen können **ab sofort mit schuldbefreiender Wirkung nur noch** an die Factoring-Gesellschaft geleistet werden (§ 407 BGB):

IBAN {{factor_iban|IBAN der Factoring-Gesellschaft}} · BIC {{factor_bic|BIC}} · Verwendungszweck: Rechnungsnummer

Unsere Rechnungen tragen künftig einen entsprechenden Abtretungsvermerk. {{rechnungen|Optional: bereits offene Rechnungen, die ebenfalls abgetreten sind (Nummern)}}
Ansprechpartner für Fragen zur Leistung bleibt weiterhin {{ansprechpartner|unser/e Ansprechpartner/in}}; Fragen zur Zahlung beantwortet die Factoring-Gesellschaft.

Bitte bestätigen Sie uns den Erhalt dieser Anzeige durch Rücksendung der Kopie.

Mit freundlichen Grüßen

{{entity.representative}}
{{entity.name}}

Kenntnis genommen: ______________________________ ({{counterparty.name}})
""",
    },
    # ── 对税务局 ──────────────────────────────────────────────────────────────
    {
        "code": "FINANZAMT_STUNDUNG",
        "name": "Antrag auf Stundung（税款延期缴纳申请·对税务局）",
        "category": "group", "language": "de",
        "description": "客户回款拖延导致一时缴不出增值税 / 企业所得税预缴时的延期申请（§ 222 AO）：说明困难、提出分期和期限、注明工资税不能申请延期。先和税务师确认再寄。" + NOTE,
        "body": """# Antrag auf Stundung gemäß § 222 AO

**{{entity.name}}** · {{entity.address}}
Steuernummer {{steuernummer|Steuernummer}}

{{finanzamt|Finanzamt (Name und Anschrift)}}

{{ort|Ort}}, den {{today}}

Sehr geehrte Damen und Herren,

hiermit beantragen wir die Stundung folgender Steuerforderung:

| Steuerart | Zeitraum | Fälligkeit | Betrag |
|---|---|---|---|
| {{steuerart|Steuerart (z. B. Umsatzsteuer-Vorauszahlung / Körperschaftsteuer-Vorauszahlung; nicht: Lohnsteuer)}} | {{zeitraum|Zeitraum}} | {{faelligkeit|Fälligkeit}} | {{betrag|Betrag EUR}} EUR |

**Begründung (erhebliche Härte, § 222 Satz 1 AO):** {{grund|Sachverhalt, z. B.: Zahlungsverzug mehrerer Kunden (Forderungen in Höhe von … EUR, fällig seit …), Einleitung von Mahnverfahren; Liquidität zur sofortigen Zahlung vorübergehend nicht vorhanden; der Anspruch ist durch die Stundung nicht gefährdet.}}

**Vorschlag:** Zahlung in {{raten|Anzahl}} Raten zu je {{rate|Rate EUR}} EUR, beginnend am {{erste_rate|Datum der ersten Rate}}, letzte Rate am {{letzte_rate|Datum der letzten Rate}}. Wir sind mit der Erhebung von Stundungszinsen (§ 234 AO) einverstanden. {{sicherheiten|Optional: angebotene Sicherheiten}}

Die laufenden Steueranmeldungen werden weiterhin fristgerecht abgegeben; die Lohnsteuer wird unverändert fristgerecht abgeführt.

Beigefügt: {{anlagen|Anlagen, z. B. Liquiditätsplanung, Aufstellung offener Forderungen, Kopien der Mahnungen}}

Mit freundlichen Grüßen

{{entity.representative}}
Geschäftsführer/in, {{entity.name}}
""",
    },
    # ── 对员工（HR 类别，员工上下文）────────────────────────────────────────────
    {
        "code": "ERKLAERUNG_KURZFRISTIG",
        "name": "Erklärung zur kurzfristigen Beschäftigung（短期用工申报表）",
        "category": "other", "language": "de",
        "description": "每个短期工每年第一次上岗前填：身份（学生 / 退休 / 有主业…）、今年在其他雇主的天数、不以此为生、变化及时告知。稽查时的关键证据；填好后在「临时用工 70 天」登记申报。" + NOTE,
        "body": """# Erklärung zur kurzfristigen Beschäftigung (§ 8 Abs. 1 Nr. 2 SGB IV) – Kalenderjahr {{jahr|Kalenderjahr}}

Arbeitgeber: **{{company.name}}**, {{company.address}}
Arbeitnehmer/in: **{{employee.name}}**, geboren am {{employee.birth_date}}, {{employee.address}}, Personalnummer {{employee.emp_no}}

## 1. Persönlicher Status (bitte zutreffend eintragen)
{{status|Status: Schüler/in · Student/in (eingeschrieben, Nachweis liegt bei) · Rentner/in · Hausfrau/-mann · sozialversicherungspflichtige Hauptbeschäftigung bei … · Sonstiges}}

## 2. Beschäftigungen im laufenden Kalenderjahr bei anderen Arbeitgebern
| Arbeitgeber | Zeitraum | Arbeitstage | Art (kurzfristig / Minijob / sonstige) |
|---|---|---|---|
| {{andere_1|Arbeitgeber 1 oder „keine“}} | {{zeitraum_1|Zeitraum}} | {{tage_1|Arbeitstage}} | {{art_1|Art}} |
| {{andere_2|Arbeitgeber 2 (optional)}} | {{zeitraum_2|Zeitraum (optional)}} | {{tage_2|Arbeitstage (optional)}} | {{art_2|Art (optional)}} |

Summe der bisherigen Arbeitstage in kurzfristigen Beschäftigungen in diesem Kalenderjahr: **{{tage_bisher|Summe Arbeitstage}}**

## 3. Erklärungen
- Ich übe die Beschäftigung **nicht berufsmäßig** aus; sie ist für mich von untergeordneter wirtschaftlicher Bedeutung. Ich bin **nicht** arbeitsuchend gemeldet und befinde mich nicht zwischen zwei Beschäftigungen / zwischen Schule und Ausbildung mit der Absicht, meinen Lebensunterhalt hieraus zu bestreiten.
- Mir ist bekannt, dass die Beschäftigung im Kalenderjahr auf **3 Monate oder 70 Arbeitstage** (alle Arbeitgeber zusammen) begrenzt ist und dass ich jede weitere Beschäftigung **vor** Aufnahme mitteilen muss.
- Ich verpflichte mich, jede Änderung meines Status (Beginn einer Hauptbeschäftigung, Arbeitslosmeldung, Exmatrikulation, weitere Beschäftigungen) unverzüglich schriftlich mitzuteilen. Unrichtige Angaben können zur rückwirkenden Sozialversicherungspflicht führen; den dadurch entstehenden Schaden habe ich zu ersetzen, soweit ich ihn zu vertreten habe.
- Steuer-ID: {{steuer_id|Steuer-Identifikationsnummer}} · Krankenkasse: {{krankenkasse|Krankenkasse}} · Rentenversicherungsnummer: {{rv_nummer|Rentenversicherungsnummer (falls bekannt)}}

{{company.address}}, den {{today}}

______________________________          ______________________________
Arbeitnehmer/in ({{employee.name}})                 Arbeitgeber ({{company.name}})
""",
    },
    {
        "code": "ERKLAERUNG_MINIJOB",
        "name": "Personalfragebogen geringfügig Beschäftigte（Minijob 人员问卷 · 含养老保险免缴申请）",
        "category": "other", "language": "de",
        "description": "Minijob 入职必填：其他 Minijob、主业、医保、税号，以及可选的 3.6 % 养老保险免缴申请（§ 6 Abs. 1b SGB VI）；是向 Minijob-Zentrale 申报的依据。" + NOTE,
        "body": """# Personalfragebogen für geringfügig entlohnte Beschäftigte (Minijob)

Arbeitgeber: **{{company.name}}**, {{company.address}}
Arbeitnehmer/in: **{{employee.name}}**, geboren am {{employee.birth_date}}, {{employee.address}}, Personalnummer {{employee.emp_no}}

| | |
|---|---|
| Steuer-Identifikationsnummer | {{steuer_id|Steuer-ID}} |
| Rentenversicherungsnummer | {{rv_nummer|Rentenversicherungsnummer}} |
| Krankenkasse | {{krankenkasse|Krankenkasse}} |
| Hauptbeschäftigung (sozialversicherungspflichtig) bei | {{hauptbeschaeftigung|Arbeitgeber der Hauptbeschäftigung oder „keine“}} |
| Weitere geringfügige Beschäftigungen | {{weitere_minijobs|Arbeitgeber und monatliches Entgelt oder „keine“}} |
| Vereinbarte Wochenarbeitszeit / monatliches Entgelt | {{wochenstunden|Wochenstunden}} Std. / {{monatsentgelt|Monatliches Entgelt EUR}} EUR |

## Erklärungen
- Ich versichere, dass mein monatliches Arbeitsentgelt aus **allen** geringfügigen Beschäftigungen zusammen die Geringfügigkeitsgrenze ({{grenze|Geringfügigkeitsgrenze EUR, z. B. 603}} EUR) nicht übersteigt. Ich teile jede weitere Beschäftigung und jede Änderung des Entgelts **vor** Beginn mit.
- Mir ist bekannt, dass ich in der gesetzlichen Rentenversicherung versicherungspflichtig bin und einen Eigenanteil von 3,6 % trage, sofern ich mich nicht befreien lasse.

## Antrag auf Befreiung von der Rentenversicherungspflicht (§ 6 Abs. 1b SGB VI) – optional
{{rv_befreiung|„Ich beantrage die Befreiung von der Versicherungspflicht in der Rentenversicherung. Mir ist bekannt, dass der Antrag für alle gleichzeitig ausgeübten geringfügigen Beschäftigungen gilt, für die Dauer der Beschäftigung bindend ist und dass ich dadurch Rentenansprüche (z. B. Erwerbsminderungsrente, Riester-Förderung) verlieren kann.“ – oder: „Ich stelle keinen Befreiungsantrag.“}}

{{company.address}}, den {{today}}

______________________________          ______________________________
Arbeitnehmer/in ({{employee.name}})                 Arbeitgeber ({{company.name}})
""",
    },
    {
        "code": "UNTERWEISUNG_NACHWEIS",
        "name": "Nachweis der Sicherheitsunterweisung（安全培训 / 岗前培训签收）",
        "category": "certificate", "language": "de",
        "description": "§ 12 ArbSchG、§ 4 DGUV Vorschrift 1 要求的培训记录：日期、内容、培训人、签字。上岗前和每年一次；事故和稽查时第一份被要求出示的文件。" + NOTE,
        "body": """# Nachweis über die Unterweisung nach § 12 ArbSchG / § 4 DGUV Vorschrift 1

Unternehmen: **{{company.name}}**, {{company.address}}
Unterwiesene/r: **{{employee.name}}**, Personalnummer {{employee.emp_no}}, Tätigkeit: {{employee.position}}
Einsatzort: {{einsatzort|Lager / Standort}} · Datum: {{datum|Datum der Unterweisung}} · Dauer: {{dauer|Dauer in Minuten}} Min. · Art: {{art|Erstunterweisung / jährliche Wiederholung / anlassbezogen (Unfall, neue Tätigkeit, neue Arbeitsmittel)}}

## Inhalte (zutreffendes wurde behandelt)
{{themen|Themen, z. B.: Gefährdungsbeurteilung des Arbeitsplatzes · Verhalten beim Containerentladen (Lastensicherung, Kippgefahr, Verkehrswege) · Heben und Tragen · Persönliche Schutzausrüstung (Sicherheitsschuhe, Handschuhe, Warnweste) · Flurförderzeuge (nur mit Berechtigung) · Umgang mit Gefahrstoffen · Verhalten bei Unfällen und Erste Hilfe · Brandschutz, Fluchtwege · Meldung von Beinaheunfällen · Arbeitszeit und Pausen · Ansprechpartner (Fachkraft für Arbeitssicherheit, Betriebsarzt, Sicherheitsbeauftragter)}}

Ausgehändigte Unterlagen / PSA: {{unterlagen|z. B. Betriebsanweisungen Nr. …, Sicherheitsschuhe Gr. …, Handschuhe}}

## Bestätigung
Ich bestätige, dass ich die oben genannten Inhalte verstanden habe, Gelegenheit zu Fragen hatte und die ausgehändigte Schutzausrüstung bestimmungsgemäß benutzen werde. Die Unterweisung wurde in einer für mich verständlichen Sprache ({{sprache|Sprache}}) durchgeführt.

{{company.address}}, den {{datum}}

______________________________          ______________________________
Unterwiesene/r ({{employee.name}})                 Unterweisende/r ({{unterweiser|Name und Funktion der unterweisenden Person}})
""",
    },
    {
        "code": "MITTEILUNG_LOHNVERZUG",
        "name": "Mitteilung über verspätete Lohnzahlung（工资晚发通知·对员工）",
        "category": "other", "language": "de",
        "description": "工资确实要晚几天发时，提前书面告知每位员工：新日期、原因、预支安排、联系人。诚实、具体、有日期——比沉默好一百倍；同时按手册第 7 节处理。" + NOTE,
        "body": """# Mitteilung zur Lohnzahlung {{monat|Abrechnungsmonat (MM/JJJJ)}}

**{{company.name}}** · {{company.address}}

An {{employee.name}}, Personalnummer {{employee.emp_no}}

{{company.address}}, den {{today}}

Sehr geehrte/r {{employee.name}},

Ihre Vergütung für {{monat}} war zum {{termin_alt|Ursprünglicher Zahltag}} zur Zahlung fällig. Wir müssen Ihnen leider mitteilen, dass die Zahlung **voraussichtlich am {{termin_neu|Neuer Zahltag}}** auf Ihrem Konto eingeht.

Grund: {{grund|Kurze, ehrliche Begründung (z. B. verspäteter Zahlungseingang eines Kunden; die Mittel sind zugesagt zum …)}}

{{abschlag|Optional: „Auf Wunsch zahlen wir Ihnen bis zum … einen Abschlag in Höhe von … EUR aus; bitte melden Sie sich bei …“ – oder Satz streichen}}

Wir bedauern die Verzögerung. Ihre Ansprüche bleiben selbstverständlich unberührt; Verzugszinsen nach § 288 BGB werden mit der Zahlung berücksichtigt. Für Fragen steht Ihnen {{ansprechpartner|Ansprechpartner/in, Telefon}} zur Verfügung. Sollten Sie durch die Verzögerung in eine Notlage geraten, sprechen Sie uns bitte sofort an.

Mit freundlichen Grüßen

{{company.representative}}
{{company.name}}
""",
    },
    {
        "code": "VORSORGE_ANGEBOT",
        "name": "Angebot arbeitsmedizinischer Vorsorge（企业医生体检邀约·对员工）",
        "category": "other", "language": "de",
        "description": "ArbMedVV 要求的体检邀约：夜班（§ 6 Abs. 3 ArbZG）、搬运重物、叉车等岗位的建议 / 强制体检，写明企业医生、期限；员工可以拒绝「建议体检」但要留记录。" + NOTE,
        "body": """# Angebot / Veranlassung arbeitsmedizinischer Vorsorge (ArbMedVV)

**{{company.name}}** · {{company.address}}

An {{employee.name}}, Personalnummer {{employee.emp_no}}, Tätigkeit: {{employee.position}}

{{company.address}}, den {{today}}

Sehr geehrte/r {{employee.name}},

aufgrund Ihrer Tätigkeit ({{anlass|Anlass, z. B. Nachtarbeit (§ 6 Abs. 3 ArbZG) · Heben und Tragen schwerer Lasten · Fahren von Flurförderzeugen · Tätigkeiten mit Hautbelastung}}) {{art|„bieten wir Ihnen eine arbeitsmedizinische **Angebotsvorsorge** an (die Teilnahme ist freiwillig)“ oder „ist eine arbeitsmedizinische **Pflichtvorsorge** erforderlich; die Tätigkeit darf nur nach Teilnahme ausgeübt bzw. fortgesetzt werden“}}.

Betriebsarzt / arbeitsmedizinischer Dienst: **{{betriebsarzt|Name, Praxis / Dienst, Adresse, Telefon}}**
Bitte vereinbaren Sie einen Termin **bis zum {{frist|Frist (Datum)}}**. Die Untersuchung findet während der Arbeitszeit statt; die Kosten trägt der Arbeitgeber. Der Arzt teilt uns nur mit, **dass** die Vorsorge stattgefunden hat – keine Befunde.

{{hinweis|Optional: Hinweis auf Wunschvorsorge (§ 5a ArbMedVV) oder auf Wiederholungsfristen}}

Bitte bestätigen Sie unten, ob Sie das Angebot annehmen.

☐ Ich nehme die Vorsorge wahr.   ☐ Ich verzichte auf die Angebotsvorsorge (nur bei Angebotsvorsorge möglich).

______________________________          ______________________________
Arbeitnehmer/in ({{employee.name}})                 {{company.representative}}, {{company.name}}
""",
    },
]
