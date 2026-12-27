"""
默认文书模板（德语 Muster）。

⚠ 这些是通用示例文本，不构成法律意见。作为人力服务商（Personaldienstleister），
  若适用 Arbeitnehmerüberlassung（AÜG）或 iGZ/BAP 等集体协议，条款需相应调整。
  正式使用前请由劳动法律师/顾问审核。HR 可在「文书模板」页修改，修改后版本号自动 +1。
"""

LEGAL_NOTE = "Muster – vor Verwendung arbeitsrechtlich prüfen lassen（示例文本，使用前请法律审核）。"

TEMPLATES = [
    {
        "code": "AV_BEFRISTET",
        "name": "Befristeter Arbeitsvertrag（定期劳动合同）",
        "category": "contract",
        "language": "de",
        "description": "定期劳动合同（§ 14 Abs. 2 TzBfG 无实质理由定期，最长 2 年）。" + LEGAL_NOTE,
        "body": """# Befristeter Arbeitsvertrag

Zwischen **{{company.name}}**, {{company.address}}, vertreten durch {{company.representative}} – nachfolgend „Arbeitgeber" –

und

**{{employee.name}}**, geboren am {{employee.birth_date}}, wohnhaft in {{employee.address}} – nachfolgend „Arbeitnehmer/in" –

wird folgender Arbeitsvertrag geschlossen:

## § 1 Beginn, Befristung und Probezeit
Das Arbeitsverhältnis beginnt am {{contract.start_date}} und ist gemäß § 14 Abs. 2 TzBfG kalendermäßig befristet bis zum {{contract.end_date}}. Es endet mit Ablauf dieses Tages, ohne dass es einer Kündigung bedarf.
Die ersten sechs Monate gelten als Probezeit (bis {{contract.probation_end}}). Während der Probezeit kann das Arbeitsverhältnis mit einer Frist von zwei Wochen gekündigt werden.

## § 2 Tätigkeit und Arbeitsort
Der/Die Arbeitnehmer/in wird als **{{contract.position}}** eingestellt. Arbeitsort ist das Lager {{contract.warehouse_code}}. Der Arbeitgeber ist berechtigt, im Rahmen des Zumutbaren andere gleichwertige Tätigkeiten und Einsatzorte zuzuweisen.

## § 3 Arbeitszeit
Die regelmäßige wöchentliche Arbeitszeit beträgt {{contract.weekly_hours}} Stunden. Lage und Verteilung richten sich nach dem Schichtplan. Die Höchstgrenzen des Arbeitszeitgesetzes werden eingehalten.

## § 4 Vergütung
Der/Die Arbeitnehmer/in erhält einen Bruttostundenlohn von {{contract.hourly_rate}} EUR. Die Vergütung wird jeweils zum Monatsende auf das Konto {{employee.iban}} überwiesen.

## § 5 Urlaub
Der Urlaubsanspruch beträgt {{contract.vacation_days}} Arbeitstage pro Kalenderjahr bei einer Fünf-Tage-Woche (gesetzlicher Mindesturlaub nach BUrlG: 20 Tage).

## § 6 Arbeitsverhinderung und Krankheit
Eine Arbeitsunfähigkeit ist unverzüglich mitzuteilen. Dauert sie länger als drei Kalendertage, ist spätestens am darauffolgenden Arbeitstag eine ärztliche Bescheinigung vorzulegen.

## § 7 Kündigung
Nach Ablauf der Probezeit gelten die gesetzlichen Kündigungsfristen ({{contract.notice_period}}). Die Kündigung bedarf der Schriftform.

## § 8 Schlussbestimmungen
Änderungen und Ergänzungen dieses Vertrages bedürfen der Textform. {{besondere_vereinbarungen|Besondere Vereinbarungen (optional)}}

{{company.address}}, den {{today}}

______________________________          ______________________________
Arbeitgeber                                        Arbeitnehmer/in ({{employee.name}})
""",
    },
    {
        "code": "AENDERUNG_LOHN",
        "name": "Änderungsvertrag – Lohnerhöhung（补充协议·涨薪）",
        "category": "amendment",
        "language": "de",
        "description": "调整时薪的合同补充协议，其余条款不变。" + LEGAL_NOTE,
        "body": """# Änderungsvereinbarung zum Arbeitsvertrag

zwischen **{{company.name}}** und **{{employee.name}}** (Personalnummer {{employee.emp_no}})

Der Arbeitsvertrag Nr. {{contract.contract_no}} vom {{contract.start_date}} wird wie folgt geändert:

## § 1 Vergütung
Mit Wirkung zum **{{gueltig_ab|Gültig ab}}** beträgt der Bruttostundenlohn **{{neuer_stundenlohn|Neuer Stundenlohn (EUR)}} EUR** (bisher {{bisheriger_stundenlohn|Bisheriger Stundenlohn (EUR)}} EUR).

## § 2 Sonstiges
{{weitere_aenderungen|Weitere Änderungen (optional)}}
Alle übrigen Bestimmungen des Arbeitsvertrages bleiben unverändert bestehen.

{{company.address}}, den {{today}}

______________________________          ______________________________
Arbeitgeber                                        Arbeitnehmer/in
""",
    },
    {
        "code": "ABMAHNUNG",
        "name": "Abmahnung（书面警告）",
        "category": "warning",
        "language": "de",
        "description": "书面警告：需写明具体事实（日期、时间、行为）、违反的义务，以及再犯将导致解雇的警示。" + LEGAL_NOTE,
        "body": """# Abmahnung

{{company.name}}
{{company.address}}

An
{{employee.name}}
{{employee.address}}

{{company.address}}, den {{today}}

Sehr geehrte/r {{employee.name}},

wir müssen Ihnen leider folgendes Fehlverhalten vorwerfen:

Am **{{vorfall_datum|Datum des Vorfalls}}** {{sachverhalt|Sachverhalt (konkret: Uhrzeit, Ort, was ist passiert)}}

Damit haben Sie gegen Ihre arbeitsvertraglichen Pflichten verstoßen, insbesondere gegen {{verletzte_pflicht|Verletzte Pflicht}}.

Wir mahnen Sie hiermit wegen dieses Verhaltens ab und fordern Sie auf, Ihre arbeitsvertraglichen Pflichten künftig ordnungsgemäß zu erfüllen.

**Wir weisen Sie ausdrücklich darauf hin, dass Sie im Wiederholungsfall mit arbeitsrechtlichen Konsequenzen bis hin zur Kündigung Ihres Arbeitsverhältnisses rechnen müssen.**

Eine Kopie dieses Schreibens wird zu Ihrer Personalakte genommen.

Mit freundlichen Grüßen

______________________________
{{company.representative}}

Erhalten am: ______________     Unterschrift Arbeitnehmer/in: ______________________
""",
    },
    {
        "code": "KUENDIGUNG_ORDENTLICH",
        "name": "Ordentliche Kündigung（普通解雇通知）",
        "category": "termination",
        "language": "de",
        "description": "普通解雇：须书面原件、亲笔签名（§ 623 BGB，电子形式无效），注意解约期、KSchG 与 Betriebsrat 听证。" + LEGAL_NOTE,
        "body": """# Kündigung des Arbeitsverhältnisses

{{company.name}}
{{company.address}}

An
{{employee.name}}
{{employee.address}}

{{company.address}}, den {{today}}

Sehr geehrte/r {{employee.name}},

hiermit kündigen wir das zwischen Ihnen und uns bestehende Arbeitsverhältnis ordentlich und fristgerecht zum **{{beendigungsdatum|Beendigungsdatum}}**, hilfsweise zum nächstmöglichen Termin.

Ihren restlichen Urlaubsanspruch von {{resturlaub|Resturlaub (Tage)}} Tagen gewähren wir Ihnen bis zum Ende des Arbeitsverhältnisses.

Wir weisen Sie darauf hin, dass Sie verpflichtet sind, sich spätestens drei Monate vor Beendigung des Arbeitsverhältnisses bzw. innerhalb von drei Tagen nach Kenntnis des Beendigungszeitpunktes persönlich bei der Agentur für Arbeit arbeitsuchend zu melden (§ 38 SGB III).

Bitte geben Sie alle Arbeitsmittel bis zum letzten Arbeitstag zurück.

Mit freundlichen Grüßen

______________________________
{{company.representative}}

Empfang bestätigt am: ______________     Unterschrift: ______________________
""",
    },
    {
        "code": "ARBEITSBESCHEINIGUNG",
        "name": "Arbeitsbescheinigung / einfaches Zeugnis（在职/工作证明）",
        "category": "certificate",
        "language": "de",
        "description": "简单工作证明（einfaches Arbeitszeugnis）：只写任职期间和岗位，不作评价。" + LEGAL_NOTE,
        "body": """# Arbeitsbescheinigung

Hiermit bestätigen wir, dass

**{{employee.name}}**, geboren am {{employee.birth_date}},

seit dem {{employee.join_date}} {{bis_formulierung|„bis heute" oder „bis zum TT.MM.JJJJ"}} in unserem Unternehmen als **{{employee.position}}** beschäftigt ist bzw. war.

Zu den Aufgaben gehörten insbesondere: {{aufgaben|Aufgaben (z. B. Kommissionierung, Verpackung, Be- und Entladen von Containern)}}

{{company.address}}, den {{today}}

______________________________
{{company.name}}
{{company.representative}}
""",
    },
    {
        "code": "AV_PROBEARBEIT",
        "name": "Befristeter Probearbeitsvertrag（有薪限期试工合同）",
        "category": "contract",
        "language": "de",
        "description": "用于候选人实际执行生产性工作或接受排班管理的有薪限期劳动合同。须在开工前完成书面签署、核验适用工资及社保申报；固定期限、提前解约条款及适用集体协议应经专业审核。" + LEGAL_NOTE,
        "body": """# Befristeter Arbeitsvertrag zur Erprobung

Zwischen **{{company.name}}**, {{company.address}}, vertreten durch {{company.representative}} – nachfolgend „Arbeitgeber“ –

und

**{{employee.name}}**, geboren am {{employee.birth_date}}, wohnhaft in {{employee.address}} – nachfolgend „Arbeitnehmer/in“ –

wird folgender befristeter Arbeitsvertrag geschlossen:

## § 1 Beginn und Befristung
Das Arbeitsverhältnis beginnt am **{{contract.start_date}}** und endet mit Ablauf des **{{contract.end_date}}**, ohne dass es einer Kündigung bedarf. Die Befristung erfolgt zum Zweck der Erprobung gemäß § 14 Abs. 1 Nr. 5 TzBfG. Die Vertragsparteien bestätigen, dass sie die rechtlichen Voraussetzungen der Befristung vor Unterzeichnung geprüft haben.

**Wichtig:** Dieser Vertrag muss vor Aufnahme der Arbeit von beiden Parteien in der gesetzlich erforderlichen Form unterzeichnet sein. Die vereinbarte Befristung ist ohne wirksame Form möglicherweise unwirksam.

## § 2 Tätigkeit und Einsatzort
Der/Die Arbeitnehmer/in wird befristet als **{{contract.position}}** beschäftigt. Einsatzort ist **{{contract.warehouse_code}} / {{einsatzort|vollständige Anschrift des Lagers}}**. Zu den Aufgaben gehören: **{{aufgaben|konkrete Tätigkeitsbeschreibung}}**. Änderungen des Einsatzes bedürfen der arbeitsvertraglichen und gesetzlichen Zulässigkeit.

## § 3 Arbeitszeit
Die regelmäßige Arbeitszeit beträgt **{{contract.weekly_hours}} Stunden pro Woche**. Die Lage der Arbeitszeit und Pausen richten sich nach dem vorab bekanntgegebenen Schichtplan und den gesetzlichen Vorgaben. Beginn und Ende jeder Arbeitszeit sind vollständig zu erfassen. Überstunden dürfen nur nach vorheriger Anordnung oder Genehmigung geleistet werden und werden nach den anwendbaren gesetzlichen, tariflichen und vertraglichen Regeln vergütet oder ausgeglichen.

## § 4 Vergütung
Der/Die Arbeitnehmer/in erhält **{{contract.hourly_rate}} EUR brutto je Arbeitsstunde**. Der Arbeitgeber prüft vor Vertragsabschluss, dass mindestens der am Beschäftigungsort und Beschäftigungsdatum geltende gesetzliche Mindestlohn sowie gegebenenfalls ein höherer Branchen- oder Tariflohn gezahlt wird. Die Abrechnung erfolgt monatlich; Auszahlung auf das vom/von der Arbeitnehmer/in benannte Konto.

## § 5 Probezeit und Kündigung während der Befristung
Die Parteien vereinbaren für dieses kurze Erprobungsarbeitsverhältnis eine Probezeit vom **{{probezeit_von|Beginn}}** bis **{{probezeit_bis|Ende}}**. Dauer und Kündigungsfrist müssen zur Vertragsdauer und Tätigkeit passen. Die Parteien vereinbaren ausdrücklich, dass das Arbeitsverhältnis während der Befristung ordentlich gekündigt werden kann. Es gelten die hierfür anwendbaren gesetzlichen oder tariflichen Kündigungsfristen: **{{kuendigungsfrist|konkrete Frist nach Prüfung}}**. Das Recht zur außerordentlichen Kündigung aus wichtigem Grund bleibt unberührt.

## § 6 Urlaub, Arbeitsverhinderung und weitere Bedingungen
Der Urlaubsanspruch richtet sich nach dem Bundesurlaubsgesetz und gegebenenfalls anwendbaren Tarifregelungen und wird für die Beschäftigungsdauer anteilig berechnet. Arbeitsverhinderung ist unverzüglich mitzuteilen. Weitere wesentliche Arbeitsbedingungen: **{{weitere_bedingungen|Angaben oder „keine“}}**.

## § 7 Sicherheit und Arbeitsaufnahme
Vor Aufnahme der jeweiligen Tätigkeit erhält der/die Arbeitnehmer/in die erforderliche arbeitsplatz- und tätigkeitsbezogene Sicherheitsunterweisung in einer verständlichen Sprache. Erforderliche persönliche Schutzausrüstung wird bereitgestellt; Erhalt und Einweisung werden dokumentiert. Tätigkeiten, für die eine Qualifikation oder gesonderte betriebliche Freigabe erforderlich ist, dürfen erst nach deren Nachweis und Freigabe ausgeübt werden. Die Unterweisungs- und Ausrüstungsnachweise werden zusätzlich im betrieblichen Onboarding dokumentiert.

## § 8 Schlussbestimmungen
Auf das Arbeitsverhältnis finden folgende Tarifverträge, Betriebsvereinbarungen oder sonstige Regelungen Anwendung: **{{tarifregelungen|konkrete Bezeichnung oder „keine“}}**. Änderungen und Ergänzungen bedürfen der gesetzlich erforderlichen Form. Im Übrigen gelten die gesetzlichen Vorschriften.

{{company.address}}, den {{today}}

______________________________          ______________________________
Arbeitgeber                                        Arbeitnehmer/in ({{employee.name}})

**HR-Prüfpunkte vor Ausgabe:** Parteien und Arbeitgeberrolle; Befristungsgrund und Vorbeschäftigung; Einsatzort und Tätigkeit; konkrete Arbeitszeit und Vergütung; Tarif-/AÜG-Anwendbarkeit; anteiliger Urlaub; wirksame Befristungsform; Kündigungsregelung; Sozialversicherung/Sofortmeldung; Mindestlohn am tatsächlichen Arbeitsdatum. Dieser Mustervertrag ersetzt keine Einzelfallprüfung.
""",
    },
    {
        "code": "SCHNUPPERTAG",
        "name": "Bestätigung Schnuppertag / Einfühlungsverhältnis（岗位了解日确认单）",
        "category": "other",
        "language": "de",
        "description": "仅适用于观察、参观、问答等非生产性岗位了解活动；不得安排实际产出、顶岗或纳入正常排班。实际劳动须改用有薪合同。" + LEGAL_NOTE,
        "body": """# Bestätigung eines Schnuppertags / Einfühlungsverhältnisses

Unternehmen: **{{company.name}}**, {{company.address}}
Interessent/in: **{{employee.name}}**, wohnhaft in {{employee.address}}
Bereich / Lager: **{{warehouse|Lager und vollständige Anschrift}}
Ansprechperson: **{{ansprechperson|Name und Funktion}}
Datum und Zeit: **{{datum_uhrzeit|Datum, Beginn und Ende}}

Der Schnuppertag dient ausschließlich dazu, den Betrieb, das Team und das Tätigkeitsumfeld kennenzulernen. Es wird kein Arbeitsverhältnis begründet und keine Verpflichtung zur Erbringung einer Arbeitsleistung vereinbart. Die Teilnahme umfasst ausschließlich Beobachtung, Erläuterungen, Fragen und – soweit freigegeben – eine begleitete Besichtigung.

Es werden keine produktiven Aufgaben, keine reguläre Schicht, keine Vertretung und keine Tätigkeiten mit Arbeitsoutput übernommen. Der/die Interessent/in erhält keine Weisungen zur Erledigung betrieblicher Aufträge. Sobald eine produktive Arbeitsleistung, Eingliederung in den Arbeitsablauf oder Schichtarbeit erforderlich wäre, wird die Tätigkeit unterbrochen und vorab ein gesonderter bezahlter Arbeitsvertrag geschlossen.

Vor dem Betreten betrieblicher Gefahrenbereiche werden die örtlichen Sicherheitsregeln erklärt. Vorgeschriebene Besucherschutzausrüstung wird für die Dauer des Besuchs ausgegeben und dokumentiert; der/die Interessent/in bleibt begleitet. Die Teilnahme an der Besichtigung ersetzt keine Unterweisung für eine spätere Beschäftigung.

Eine freiwillige Erstattung notwendiger Fahrt- oder Verpflegungskosten ist keine Vergütung für Arbeitsleistung: **{{kostenerstattung|keine / Art und Höchstbetrag}}**.

______________________________          ______________________________
Unternehmen / Ansprechperson             Interessent/in

Datum: ______________________
""",
    },
]


# ─────────────────────────────────────────────────────────────────────────────
# 工人合同模板组（2026-10）：派遣 / 固定月薪 + Zeitkonto / 随叫随到 / 框架协议 + 单次用工 / Minijob /
# Zeitkonto 补充协议 / 最低工资调整。共同条款放在下面的常量里，保证各模板一致。
# ─────────────────────────────────────────────────────────────────────────────
_PARTIES = """Zwischen **{{company.name}}**, {{company.address}}, vertreten durch {{company.representative}} – nachfolgend „Arbeitgeber“ –

und

**{{employee.name}}**, geboren am {{employee.birth_date}}, wohnhaft in {{employee.address}} – nachfolgend „Arbeitnehmer/in“ –"""

_SIGN = """{{company.address}}, den {{today}}

______________________________          ______________________________
Arbeitgeber                                        Arbeitnehmer/in ({{employee.name}})

Der/Die Arbeitnehmer/in bestätigt, eine von beiden Seiten unterschriebene Ausfertigung dieses Vertrages erhalten zu haben.

______________________________
Arbeitnehmer/in"""

_KUENDIGUNG = """Die Kündigung bedarf der Schriftform (§ 623 BGB); eine Kündigung per E-Mail, SMS oder Messenger ist unwirksam. Will der/die Arbeitnehmer/in geltend machen, dass eine Kündigung sozial ungerechtfertigt oder aus anderen Gründen unwirksam ist, muss er/sie innerhalb von **drei Wochen** nach Zugang der schriftlichen Kündigung Klage beim Arbeitsgericht erheben (§ 4 KSchG)."""

_AUSSCHLUSS = """## Ausschlussfrist
Ansprüche aus dem Arbeitsverhältnis verfallen, wenn sie nicht innerhalb von drei Monaten nach Fälligkeit in Textform gegenüber der anderen Vertragspartei geltend gemacht werden. Dies gilt **nicht** für Ansprüche auf den gesetzlichen Mindestlohn (MiLoG) oder auf ein tarifliches bzw. gesetzlich festgesetztes Mindestentgelt, für Ansprüche aus der Verletzung des Lebens, des Körpers oder der Gesundheit, für Ansprüche aus vorsätzlichen oder grob fahrlässigen Pflichtverletzungen sowie für sonstige Ansprüche, die kraft Gesetzes nicht ausgeschlossen werden können."""

_PFLICHTEN = """## Ausweis- und Mitwirkungspflichten
Der/Die Arbeitnehmer/in ist verpflichtet, bei der Arbeit einen gültigen Personalausweis, Pass oder Ersatzdokument mitzuführen und auf Verlangen vorzulegen (§ 2a SchwarzArbG – Logistikgewerbe). Beginn und Ende der Arbeitszeit sind über das betriebliche Zeiterfassungssystem (Stempeln per App, Tablet oder Ausweis) vollständig zu erfassen. Arbeitsunfähigkeit ist unverzüglich mitzuteilen; ab dem vierten Kalendertag ist eine ärztliche Feststellung vorzulegen bzw. die elektronische AU abrufbar zu machen."""

_SCHLUSS = """## Schlussbestimmungen
Dieser Vertrag wird schriftlich in zwei Exemplaren ausgefertigt; jede Partei erhält ein unterschriebenes Exemplar. Änderungen und Ergänzungen bedürfen mindestens der Textform; die Befristung eines Arbeitsverhältnisses bedarf stets der Schriftform (§ 14 Abs. 4 TzBfG). Übersetzungen dienen nur dem Verständnis; maßgeblich ist die deutsche Fassung. Sollte eine Bestimmung unwirksam sein, bleibt der Vertrag im Übrigen wirksam. {{besondere_vereinbarungen|Besondere Vereinbarungen (optional)}}"""

_MINDESTLOHN_DYNAMISCH = """Liegt der vereinbarte Stundenlohn zu irgendeinem Zeitpunkt unter dem jeweils geltenden gesetzlichen Mindestlohn oder einem auf das Arbeitsverhältnis anwendbaren höheren Mindest- bzw. Tarifentgelt, gilt ab diesem Zeitpunkt automatisch dieses höhere Entgelt als vereinbart. Der Arbeitgeber teilt die Änderung spätestens am Tag ihres Wirksamwerdens schriftlich mit (§ 3 NachwG)."""

TEMPLATES += [
    {
        "code": "AV_AUEG",
        "name": "Arbeitsvertrag Arbeitnehmerüberlassung（派遣员工劳动合同·适用 GVP 集体合同）",
        "category": "contract",
        "language": "de",
        "description": "派遣（AÜG）员工的无固定期限劳动合同，按 § 8 Abs. 4 AÜG 整体引用 GVP–DGB 派遣集体合同。"
                       "不适用集体合同时须删除 § 3 并从第一天起同工同酬。必须附上联邦劳动局给派遣员工的说明页（Merkblatt，母语版）。" + LEGAL_NOTE,
        "body": """# Arbeitsvertrag für Arbeitnehmer/innen in der Arbeitnehmerüberlassung

""" + _PARTIES + """

wird folgender unbefristeter Arbeitsvertrag geschlossen:

## § 1 Arbeitnehmerüberlassung
Der Arbeitgeber besitzt die Erlaubnis zur Arbeitnehmerüberlassung nach § 1 AÜG, erteilt von der Bundesagentur für Arbeit, {{erlaubnis_behoerde|Erteilende Regionaldirektion der BA}}, am {{erlaubnis_datum|Datum der Erlaubnis}}. Der Arbeitgeber wird den Wegfall der Erlaubnis unverzüglich mitteilen.
Der/Die Arbeitnehmer/in wird als Leiharbeitnehmer/in eingestellt und ist damit einverstanden, bei Kunden (Entleihern) eingesetzt zu werden. Vor jeder Überlassung wird er/sie in Textform darüber informiert, dass er/sie als Leiharbeitnehmer/in tätig wird, sowie über Entleiher, Einsatzort und Tätigkeit (§ 11 Abs. 2 AÜG). Das Merkblatt der Bundesagentur für Arbeit für Leiharbeitnehmer/innen wurde in der Sprache {{merkblatt_sprache|Sprache des Merkblatts}} ausgehändigt.

## § 2 Tätigkeit, Einsatzort, Höchstüberlassungsdauer
Der/Die Arbeitnehmer/in wird als **{{contract.position}}** beschäftigt (Lager-, Umschlag- und Logistiktätigkeiten, z. B. Be- und Entladen von Containern, Kommissionierung, Verpackung). Die Einsätze erfolgen im Raum {{einsatzgebiet|Einsatzgebiet, z. B. Großraum Düsseldorf / NRW}}. Ein Einsatz bei demselben Entleiher dauert höchstens 18 aufeinanderfolgende Monate, soweit nicht ein Tarifvertrag der Einsatzbranche eine andere Dauer zulässt (§ 1 Abs. 1b AÜG). Bei einem bestreikten Entleiher wird der/die Arbeitnehmer/in nicht eingesetzt (§ 11 Abs. 5 AÜG).

## § 3 Anwendbare Tarifverträge
Auf das Arbeitsverhältnis finden die zwischen dem **Gesamtverband der Personaldienstleister e. V. (GVP)** und den Mitgliedsgewerkschaften des DGB abgeschlossenen Tarifverträge der Zeitarbeit (Manteltarifvertrag, Entgeltrahmen-, Entgelt- und Branchenzuschlagstarifverträge) in ihrer jeweils gültigen Fassung **in vollem Umfang** Anwendung (§ 8 Abs. 4 AÜG). Soweit dieser Vertrag günstigere Regelungen enthält, gehen diese vor. Spätestens nach neun Monaten Überlassung an denselben Entleiher erhält der/die Arbeitnehmer/in das gleiche Arbeitsentgelt wie vergleichbare Stammbeschäftigte (Equal Pay), soweit nicht ein Branchenzuschlagstarifvertrag nach § 8 Abs. 4 Satz 2 AÜG eine stufenweise Heranführung vorsieht.

## § 4 Arbeitszeit und Arbeitszeitkonto
Die regelmäßige monatliche Arbeitszeit beträgt **{{monatsstunden|Monatsstunden lt. Tarif, z. B. 151,67}} Stunden** (wöchentlich {{contract.weekly_hours}} Stunden). Lage und Verteilung richten sich nach den Arbeitszeiten beim jeweiligen Entleiher. Abweichungen werden auf einem Arbeitszeitkonto nach den Regeln des Manteltarifvertrages erfasst. **Einsatzfreie Zeiten werden vergütet**; das Arbeitszeitkonto darf hierfür nur im tariflich zulässigen Rahmen herangezogen werden, das Beschäftigungsrisiko trägt der Arbeitgeber (§ 11 Abs. 4 Satz 2 AÜG).

## § 5 Vergütung
Der/Die Arbeitnehmer/in ist in die **Entgeltgruppe {{entgeltgruppe|Entgeltgruppe (EG)}}** eingruppiert. Der Stundenlohn beträgt derzeit **{{contract.hourly_rate}} EUR brutto** zuzüglich der tariflichen Zuschläge und Branchenzuschläge. """ + _MINDESTLOHN_DYNAMISCH + """
Die Vergütung wird monatlich abgerechnet und spätestens am {{faelligkeit|Fälligkeit, z. B. 15. des Folgemonats}} auf das Konto {{employee.iban}} gezahlt. Zuschläge und sonstige variable Bestandteile eines Monats werden mit der Abrechnung des Folgemonats ausgezahlt.

## § 6 Urlaub
Der Urlaubsanspruch richtet sich nach dem Manteltarifvertrag und beträgt mindestens {{contract.vacation_days}} Arbeitstage pro Kalenderjahr bei einer Fünf-Tage-Woche.

## § 7 Probezeit und Kündigung
Die ersten sechs Monate gelten als Probezeit. Die Kündigungsfristen richten sich nach dem Manteltarifvertrag, im Übrigen nach § 622 BGB ({{contract.notice_period}}). """ + _KUENDIGUNG + """

""" + _PFLICHTEN + """

""" + _AUSSCHLUSS + """

""" + _SCHLUSS + """

""" + _SIGN,
    },
    {
        "code": "AV_FESTGEHALT_ZEITKONTO",
        "name": "Arbeitsvertrag Festgehalt mit Arbeitszeitkonto（固定月薪 + Zeitkonto 劳动合同）",
        "category": "contract",
        "language": "de",
        "description": "自营仓库作业 / 承揽项目员工：固定月薪，超出或不足的工时进 Zeitkonto（MiLoG § 2 Abs. 2：每月最多合同工时的 50 %，12 个月内结清）。"
                       "与系统的工资月 / Zeitkonto 流程一致。" + LEGAL_NOTE,
        "body": """# Arbeitsvertrag (Festgehalt mit Arbeitszeitkonto)

""" + _PARTIES + """

wird folgender Arbeitsvertrag geschlossen:

## § 1 Beginn, Dauer, Probezeit
Das Arbeitsverhältnis beginnt am {{contract.start_date}}. {{befristung|Befristung (optional), z. B. „Es ist nach § 14 Abs. 2 TzBfG befristet bis zum …“}} Die ersten sechs Monate gelten als Probezeit; in dieser Zeit beträgt die Kündigungsfrist zwei Wochen.

## § 2 Tätigkeit und Arbeitsort
Der/Die Arbeitnehmer/in wird als **{{contract.position}}** beschäftigt. Arbeitsort ist {{contract.warehouse_code}} / {{einsatzort|Anschrift des Lagers}}. Der Arbeitgeber kann im Rahmen des Zumutbaren andere gleichwertige Tätigkeiten und Einsatzorte im Umkreis von {{umkreis_km|Umkreis in km}} km zuweisen.

## § 3 Arbeitszeit
Die regelmäßige wöchentliche Arbeitszeit beträgt **{{contract.weekly_hours}} Stunden** an {{arbeitstage|Arbeitstage, z. B. Montag bis Freitag}}, im Schichtbetrieb nach Schichtplan. Pausen richten sich nach § 4 ArbZG. Der Arbeitgeber kann aus betrieblichen Gründen Mehrarbeit anordnen; Mehrarbeit wird nur auf Anordnung oder mit Billigung geleistet.

## § 4 Vergütung
Der/Die Arbeitnehmer/in erhält ein festes monatliches Bruttogehalt von **{{monatsgehalt|Monatsgehalt brutto (EUR)}} EUR**, unabhängig von der Zahl der Arbeitstage im Monat. """ + _MINDESTLOHN_DYNAMISCH + """
Zuschläge für Nacht-, Sonntags- und Feiertagsarbeit werden nach der jeweils geltenden betrieblichen Regelung gezahlt. Variable Bestandteile (Zuschläge, Prämien, Akkord) eines Monats werden mit der Abrechnung des Folgemonats ausgezahlt. Das Gehalt ist zum Monatsende fällig und wird auf das Konto {{employee.iban}} überwiesen.

## § 5 Arbeitszeitkonto
(1) Die Differenz zwischen der tatsächlich geleisteten und der vertraglichen Arbeitszeit wird auf einem Arbeitszeitkonto erfasst. Bezahlter Urlaub, Arbeitsunfähigkeit und gesetzliche Feiertage gelten als mit der vertraglichen Arbeitszeit erfüllt.
(2) Das Konto darf höchstens **{{zk_plus|Höchstes Plus in Stunden, z. B. 120}} Plusstunden** und **{{zk_minus|Höchstes Minus in Stunden, z. B. 40}} Minusstunden** aufweisen. In einem Kalendermonat dürfen höchstens 50 % der vertraglichen Monatsarbeitszeit eingestellt werden (§ 2 Abs. 2 MiLoG); darüber hinausgehende Stunden werden mit der Abrechnung des Folgemonats vergütet.
(3) Plusstunden werden spätestens innerhalb von zwölf Kalendermonaten nach ihrer Erfassung durch bezahlte Freizeit oder durch Auszahlung ausgeglichen. Den Zeitpunkt des Freizeitausgleichs legen die Parteien einvernehmlich fest, wobei die Wünsche des/der Arbeitnehmer/in angemessen berücksichtigt werden.
(4) Minusstunden entstehen nur, wenn der Arbeitgeber Arbeit angeboten hat und der/die Arbeitnehmer/in sie nicht leistet, oder auf Wunsch des/der Arbeitnehmer/in. Fehlt Arbeit aus Gründen, die der Arbeitgeber zu vertreten hat, entstehen keine Minusstunden.
(5) Der Kontostand wird monatlich mitgeteilt. Bei Beendigung des Arbeitsverhältnisses werden Plusstunden ausgezahlt; Minusstunden im Sinne von Abs. 4 werden mit der letzten Vergütung verrechnet, soweit die Pfändungsfreigrenzen dies zulassen.

## § 6 Urlaub
Der Urlaubsanspruch beträgt {{contract.vacation_days}} Arbeitstage pro Kalenderjahr bei einer Fünf-Tage-Woche.

## § 7 Kündigung
Nach der Probezeit gelten die gesetzlichen Kündigungsfristen des § 622 BGB ({{contract.notice_period}}). """ + _KUENDIGUNG + """

""" + _PFLICHTEN + """

""" + _AUSSCHLUSS + """

""" + _SCHLUSS + """

""" + _SIGN,
    },
    {
        "code": "AV_ABRUF",
        "name": "Teilzeitvertrag mit Arbeit auf Abruf（随叫随到·有最低工时的兼职合同）",
        "category": "contract",
        "language": "de",
        "description": "§ 12 TzBfG：必须约定每周最低工时（不约定则按 20 小时/周计），可多叫最多 25 %；每次至少连续 3 小时，至少提前 4 天通知。"
                       "最低工时即使没叫也要付钱。只用于自营业务，不用于派遣员工（派遣员工的空档期风险由公司承担）。" + LEGAL_NOTE,
        "body": """# Teilzeitarbeitsvertrag mit Arbeit auf Abruf (§ 12 TzBfG)

""" + _PARTIES + """

wird folgender Arbeitsvertrag geschlossen:

## § 1 Beginn und Tätigkeit
Das Arbeitsverhältnis beginnt am {{contract.start_date}}. Der/Die Arbeitnehmer/in wird als **{{contract.position}}** in {{contract.warehouse_code}} / {{einsatzort|Anschrift des Lagers}} beschäftigt. Dieser Vertrag gilt nicht für eine Überlassung an Dritte.

## § 2 Arbeit auf Abruf
(1) Die Arbeitsleistung ist entsprechend dem Arbeitsanfall zu erbringen. Die **wöchentliche Mindestarbeitszeit beträgt {{mindeststunden|Mindeststunden pro Woche}} Stunden**. Der Arbeitgeber darf zusätzlich bis zu 25 % dieser Mindestarbeitszeit abrufen.
(2) Der Arbeitgeber teilt die Lage der Arbeitszeit jeweils **mindestens vier Tage im Voraus** mit (Einsatzplan per App oder Messenger). Erfolgt die Mitteilung später, ist der/die Arbeitnehmer/in nicht zur Arbeitsleistung verpflichtet.
(3) Jeder Abruf umfasst mindestens **drei aufeinanderfolgende Stunden**.
(4) Ruft der Arbeitgeber in einer Woche weniger als die Mindestarbeitszeit ab, wird die Mindestarbeitszeit dennoch vergütet.
(5) Die tägliche Arbeitszeit wird mit Beginn und Ende erfasst; Grundlage der Abrechnung sind die bestätigten Stunden.

## § 3 Vergütung
Der Stundenlohn beträgt **{{contract.hourly_rate}} EUR brutto**. """ + _MINDESTLOHN_DYNAMISCH + """
Die Abrechnung erfolgt monatlich; Stunden, die erst nach dem Abrechnungsstichtag bestätigt werden, werden mit dem Folgemonat abgerechnet. Zahlung auf das Konto {{employee.iban}}.

## § 4 Urlaub und Entgeltfortzahlung
Der Urlaubsanspruch beträgt anteilig {{contract.vacation_days}} Arbeitstage im Kalenderjahr bezogen auf die durchschnittliche Zahl der Arbeitstage pro Woche. Für Urlaub, Arbeitsunfähigkeit und Feiertage wird die Vergütung nach dem Durchschnitt der letzten drei Monate fortgezahlt (§ 12 Abs. 4, 5 TzBfG).

## § 5 Probezeit und Kündigung
Die ersten sechs Monate gelten als Probezeit mit einer Kündigungsfrist von zwei Wochen. Danach gelten die gesetzlichen Fristen des § 622 BGB. """ + _KUENDIGUNG + """

""" + _PFLICHTEN + """

""" + _AUSSCHLUSS + """

""" + _SCHLUSS + """

""" + _SIGN,
    },
    {
        "code": "RAHMEN_KURZFRISTIG",
        "name": "Rahmenvereinbarung für kurzfristige Einsätze（临时用工框架协议·不产生劳动关系）",
        "category": "contract",
        "language": "de",
        "description": "临时邀约用：本身不是劳动合同，双方都没有义务；每次实际上岗前另签一份《单次用工合同》（EINSATZ_KURZFRISTIG）。"
                       "短期用工（kurzfristige Beschäftigung）每个日历年最多 3 个月或 70 个工作日，且不能是以此为业的人。只用于自营业务，不用于派遣。" + LEGAL_NOTE,
        "body": """# Rahmenvereinbarung über kurzfristige Arbeitseinsätze

""" + _PARTIES + """

## § 1 Gegenstand
(1) Der Arbeitgeber bietet bei Bedarf (z. B. Containerentladung, Saisonspitzen, Projekte) kurzfristige Arbeitseinsätze an. Diese Rahmenvereinbarung regelt nur die Bedingungen solcher Einsätze. **Sie begründet kein Arbeitsverhältnis.** Weder ist der Arbeitgeber verpflichtet, Einsätze anzubieten, noch ist der/die Beschäftigte verpflichtet, angebotene Einsätze anzunehmen.
(2) Für jeden angenommenen Einsatz wird **vor Arbeitsbeginn** ein gesonderter, schriftlich unterzeichneter befristeter Arbeitsvertrag (Einsatzvertrag) geschlossen. Ohne unterschriebenen Einsatzvertrag findet kein Einsatz statt. Ein Arbeitsverhältnis besteht nur für die Dauer des jeweiligen Einsatzes.

## § 2 Bedingungen der Einsätze
(1) Stundenlohn: **{{contract.hourly_rate}} EUR brutto**, mindestens der jeweils geltende gesetzliche Mindestlohn.
(2) Einsatzorte: Lager im Raum {{einsatzgebiet|Einsatzgebiet}}. Tätigkeiten: Lager- und Umschlagstätigkeiten.
(3) Die Arbeitszeit wird mit Beginn und Ende erfasst. Abrechnung monatlich; Zahlung auf das Konto {{employee.iban}}.
(4) Für die Dauer eines Einsatzes gelten die gesetzlichen Regeln zu Urlaub (anteilig, ggf. Abgeltung), Entgeltfortzahlung und Arbeitsschutz.

## § 3 Kurzfristige Beschäftigung (§ 8 Abs. 1 Nr. 2 SGB IV)
(1) Die Einsätze sollen als kurzfristige Beschäftigung ausgestaltet sein: im Kalenderjahr insgesamt höchstens **drei Monate oder 70 Arbeitstage**, und nicht berufsmäßig.
(2) Der/Die Beschäftigte erklärt vor dem ersten Einsatz jedes Kalenderjahres schriftlich, welche kurzfristigen Beschäftigungen er/sie im laufenden Jahr bereits ausgeübt hat, und teilt weitere unverzüglich mit. Unrichtige Angaben können zur Nachforderung von Sozialversicherungsbeiträgen führen.
(3) Wird die Grenze erreicht, werden keine weiteren Einsätze nach dieser Vereinbarung angeboten; eine Beschäftigung ist dann nur nach einem anderen Vertragsmodell möglich.

## § 4 Kontakt und Einsatzangebote
Einsatzangebote erfolgen über {{kanal|Kanal, z. B. WhatsApp-Gruppe / App}}. Ein Angebot gilt erst mit Unterzeichnung des Einsatzvertrages als angenommen.

## § 5 Laufzeit
Diese Rahmenvereinbarung gilt bis zum {{rahmen_ende|Ende der Rahmenvereinbarung, z. B. 31.12. des Jahres}} und kann von beiden Seiten jederzeit ohne Frist in Textform beendet werden; bereits geschlossene Einsatzverträge bleiben unberührt.

""" + _PFLICHTEN + """

""" + _SCHLUSS + """

""" + _SIGN,
    },
    {
        "code": "EINSATZ_KURZFRISTIG",
        "name": "Einsatzvertrag – befristeter Arbeitsvertrag für einen Einsatz（单次用工合同）",
        "category": "contract",
        "language": "de",
        "description": "每次上岗前签署（书面签字，§ 14 Abs. 4 TzBfG），配合框架协议使用。同一个人第一次可以不写理由（sachgrundlos），"
                       "以后每次都需要实际理由（例如某个项目、旺季的临时需求），请如实填写。" + LEGAL_NOTE,
        "body": """# Einsatzvertrag (befristeter Arbeitsvertrag)

""" + _PARTIES + """

wird auf Grundlage der Rahmenvereinbarung vom {{rahmen_datum|Datum der Rahmenvereinbarung}} folgender befristeter Arbeitsvertrag geschlossen:

## § 1 Einsatz und Befristung
(1) Das Arbeitsverhältnis beginnt am **{{einsatz_von|Erster Einsatztag}}** und endet mit Ablauf des **{{einsatz_bis|Letzter Einsatztag}}**, ohne dass es einer Kündigung bedarf.
(2) Die Befristung erfolgt {{befristungsgrund|Befristungsgrund: „ohne Sachgrund nach § 14 Abs. 2 TzBfG“ (nur bei erster Beschäftigung) oder Sachgrund, z. B. „wegen vorübergehenden Mehrbedarfs für das Projekt … (§ 14 Abs. 1 Nr. 1 TzBfG)“}}.
(3) Einsatzort: **{{einsatzort|Lager / Anschrift}}**. Tätigkeit: **{{taetigkeit|Tätigkeit, z. B. Entladen von Containern}}**.
(4) Geplante Arbeitszeit: {{arbeitszeit|Arbeitszeiten, z. B. 07:00–15:30 Uhr, 30 Min. Pause}}. Die tatsächliche Arbeitszeit wird mit Beginn und Ende erfasst und vergütet.

## § 2 Vergütung
Stundenlohn **{{contract.hourly_rate}} EUR brutto**, mindestens der gesetzliche Mindestlohn. Die Abrechnung erfolgt mit der nächsten Monatsabrechnung.

## § 3 Sozialversicherung
Der Einsatz ist als kurzfristige Beschäftigung vorgesehen. Der/Die Arbeitnehmer/in bestätigt: Im laufenden Kalenderjahr wurden einschließlich dieses Einsatzes bisher **{{tage_bisher|Bisherige Arbeitstage im Jahr inkl. dieses Einsatzes}} Arbeitstage** in kurzfristigen Beschäftigungen geleistet; er/sie übt die Tätigkeit nicht berufsmäßig aus.

## § 4 Im Übrigen
Im Übrigen gelten die Bedingungen der Rahmenvereinbarung. Eine Kündigung während des Einsatzes ist mit der gesetzlichen Frist möglich (§ 15 Abs. 4 TzBfG). """ + _KUENDIGUNG + """

""" + _SIGN,
    },
    {
        "code": "AV_MINIJOB",
        "name": "Arbeitsvertrag Minijob（Minijob 劳动合同）",
        "category": "contract",
        "language": "de",
        "description": "月收入不超过当年 Minijob 上限（随最低工资变化，2026 年 603 €）。合同写固定月工时，系统在最低工资调整时会检查是否超限。"
                       "养老保险默认缴纳，员工可书面申请免除。" + LEGAL_NOTE,
        "body": """# Arbeitsvertrag für eine geringfügig entlohnte Beschäftigung (Minijob)

""" + _PARTIES + """

wird folgender Arbeitsvertrag geschlossen:

## § 1 Beginn und Tätigkeit
Das Arbeitsverhältnis beginnt am {{contract.start_date}}. Der/Die Arbeitnehmer/in wird als **{{contract.position}}** in {{contract.warehouse_code}} beschäftigt. Die ersten sechs Monate gelten als Probezeit mit einer Kündigungsfrist von zwei Wochen.

## § 2 Arbeitszeit
Die Arbeitszeit beträgt **{{monatsstunden|Stunden pro Monat}} Stunden pro Monat**; die Lage wird nach Einsatzplan mindestens vier Tage im Voraus festgelegt.

## § 3 Vergütung und Verdienstgrenze
Der Stundenlohn beträgt **{{contract.hourly_rate}} EUR brutto**. """ + _MINDESTLOHN_DYNAMISCH + """
Die Parteien gehen davon aus, dass das regelmäßige monatliche Arbeitsentgelt die **jeweils geltende Geringfügigkeitsgrenze** nicht übersteigt. Würde sie durch eine Lohnerhöhung überschritten, passen die Parteien die Monatsstunden einvernehmlich an oder führen das Arbeitsverhältnis als sozialversicherungspflichtige Beschäftigung fort.

## § 4 Rentenversicherung und weitere Beschäftigungen
Der/Die Arbeitnehmer/in ist in der Rentenversicherung versicherungspflichtig und kann sich auf schriftlichen Antrag befreien lassen; das Merkblatt der Minijob-Zentrale wurde ausgehändigt. Weitere Beschäftigungen (auch Minijobs) sind dem Arbeitgeber vor Aufnahme und laufend mitzuteilen.

## § 5 Urlaub, Entgeltfortzahlung
Es gelten die gesetzlichen Regeln wie für Vollzeitbeschäftigte, anteilig nach Arbeitstagen ({{contract.vacation_days}} Arbeitstage bezogen auf eine Fünf-Tage-Woche).

## § 6 Kündigung
Nach der Probezeit gelten die Fristen des § 622 BGB. """ + _KUENDIGUNG + """

""" + _PFLICHTEN + """

""" + _AUSSCHLUSS + """

""" + _SCHLUSS + """

""" + _SIGN,
    },
    {
        "code": "ZUSATZ_ZEITKONTO",
        "name": "Zusatzvereinbarung Arbeitszeitkonto（Zeitkonto 补充协议·给现有合同补签）",
        "category": "amendment",
        "language": "de",
        "description": "给已有合同（没有 Zeitkonto 条款的）补签，内容与系统 Zeitkonto 规则一致。" + LEGAL_NOTE,
        "body": """# Zusatzvereinbarung zum Arbeitsvertrag: Arbeitszeitkonto

zwischen **{{company.name}}** und **{{employee.name}}** (Personalnummer {{employee.emp_no}}) zum Arbeitsvertrag Nr. {{contract.contract_no}} vom {{contract.start_date}}.

Mit Wirkung zum **{{gueltig_ab|Gültig ab}}** wird ein Arbeitszeitkonto eingerichtet:

(1) Die Differenz zwischen geleisteter und vertraglicher Arbeitszeit ({{contract.weekly_hours}} Stunden/Woche) wird monatlich auf dem Arbeitszeitkonto erfasst. Bezahlter Urlaub, Arbeitsunfähigkeit und Feiertage gelten als mit der vertraglichen Arbeitszeit erfüllt.
(2) Grenzen: höchstens {{zk_plus|Höchstes Plus in Stunden}} Plusstunden und {{zk_minus|Höchstes Minus in Stunden}} Minusstunden. Je Kalendermonat werden höchstens 50 % der vertraglichen Monatsarbeitszeit eingestellt (§ 2 Abs. 2 MiLoG); darüber hinausgehende Stunden werden mit der Abrechnung des Folgemonats vergütet.
(3) Plusstunden werden innerhalb von zwölf Kalendermonaten durch bezahlte Freizeit oder Auszahlung ausgeglichen.
(4) Minusstunden entstehen nur bei angebotener, aber nicht geleisteter Arbeit oder auf Wunsch des/der Arbeitnehmer/in, nicht bei fehlender Arbeit aus Gründen des Arbeitgebers.
(5) Der Kontostand wird monatlich mitgeteilt. Bei Beendigung werden Plusstunden ausgezahlt; Minusstunden nach Abs. 4 werden im Rahmen der Pfändungsfreigrenzen verrechnet.
(6) Variable Vergütungsbestandteile eines Monats werden mit der Abrechnung des Folgemonats ausgezahlt.

Alle übrigen Bestimmungen des Arbeitsvertrages bleiben unverändert.

""" + _SIGN,
    },
    {
        "code": "AENDERUNG_MINDESTLOHN",
        "name": "Mitteilung / Änderung der Vergütung – Mindestlohn oder Tarif（最低工资 / 集体合同调薪通知与补充协议）",
        "category": "amendment",
        "language": "de",
        "description": "最低工资或集体合同工资上调时由系统批量生成（政策变更联动），同时满足书面告知义务（§ 3 NachwG，最晚在生效当天）。"
                       "合同里已有自动跟随最低工资条款的员工，签字只是确认收到。" + LEGAL_NOTE,
        "body": """# Mitteilung über die Änderung der Vergütung und Änderungsvereinbarung

zwischen **{{company.name}}** und **{{employee.name}}** (Personalnummer {{employee.emp_no}}) zum Arbeitsvertrag Nr. {{contract.contract_no}} vom {{contract.start_date}}.

## § 1 Anlass
{{anlass|Anlass, z. B. „Erhöhung des gesetzlichen Mindestlohns durch die Fünfte Mindestlohnanpassungsverordnung“}}.

## § 2 Neue Vergütung
Mit Wirkung zum **{{gueltig_ab|Gültig ab}}** beträgt die Vergütung **{{neue_verguetung|Neue Vergütung, z. B. „14,60 EUR brutto je Stunde“}}** (bisher {{bisherige_verguetung|Bisherige Vergütung}}).
Liegt die vereinbarte Vergütung künftig unter dem jeweils geltenden gesetzlichen Mindestlohn oder einem anwendbaren höheren Mindest- bzw. Tarifentgelt, gilt automatisch dieses höhere Entgelt als vereinbart; der Arbeitgeber teilt die Änderung schriftlich mit.

## § 3 Sonstiges
{{weitere_aenderungen|Weitere Änderungen (optional), z. B. Anpassung der Monatsstunden bei Minijob}}
Alle übrigen Bestimmungen des Arbeitsvertrages bleiben unverändert. Diese Mitteilung erfüllt zugleich die Pflicht nach § 3 NachwG.

""" + _SIGN,
    },
]

# ─────────────────────────────────────────────────────────────────────────────
# 学徒（Berufsausbildung，BBiG）：培训合同 Muster。优先用 IHK 的合同表格；系统检查见 services/ausbildung.py。
# ─────────────────────────────────────────────────────────────────────────────
TEMPLATES += [
    {
        "code": "AV_AUSBILDUNG",
        "name": "Berufsausbildungsvertrag – Muster（双元制培训合同 · 优先用 IHK 表格）",
        "category": "contract",
        "language": "de",
        "description": "学徒培训合同（Berufsausbildungsvertrag，§§ 10–26 BBiG）的德语 Muster。⚠ 正式签约请优先用当地 IHK 的合同表格"
                       "（Vertragsformular der zuständigen IHK，或 IHK 网上登记生成的合同）——IHK 登记（§ 36 BBiG）按它的格式审核；"
                       "这份只用来提前准备内容和内部存档。占位符：培训职业、培训月数、每个培训年的月津贴（不能低于入学年份的法定最低标准，"
                       "§ 17 Abs. 2 BBiG，且每年上涨）、职业学校天数、试用期（1–4 个月，§ 20 BBiG）、带教人（要有 AEVO 资格）。"
                       "在「人事档案 › 签订合同」选合同类型「培训合同 Ausbildung」保存后，这些值会自动带进来。"
                       "未成年人要由父母（法定代理人）一起签字，并且入职前要有体检证明（§ 32 JArbSchG）。"
                       "合同里写明学徒不作为派遣员工出借（需 IHK / 律师确认）。" + LEGAL_NOTE,
        "body": """# Berufsausbildungsvertrag (Muster)

**Hinweis:** Vorrangig ist das Vertragsformular der zuständigen IHK ({{ihk|Zuständige IHK, z. B. IHK zu Dortmund}}) zu verwenden; es enthält alle Angaben für die Eintragung in das Verzeichnis der Berufsausbildungsverhältnisse (§§ 34–36 BBiG). Dieses Muster dient nur der Vorbereitung und ersetzt keine Rechtsberatung.

Zwischen dem/der Ausbildenden **{{company.name}}**, {{company.address}}, vertreten durch {{company.representative}}

und dem/der Auszubildenden **{{employee.name}}**, geboren am {{employee.birth_date}}, wohnhaft in {{employee.address}},
gesetzlich vertreten durch {{gesetzlicher_vertreter|Gesetzliche Vertreter bei Minderjährigen: Name, Anschrift (optional)}}

wird nach Maßgabe des Berufsbildungsgesetzes (BBiG) und der Ausbildungsordnung folgender Vertrag zur Ausbildung im Ausbildungsberuf **{{beruf|Ausbildungsberuf, z. B. Fachlagerist/in}}** geschlossen:

## § 1 Ausbildungszeit und Probezeit
(1) Die Ausbildungszeit beträgt nach der Ausbildungsordnung {{dauer_monate|Ausbildungsdauer in Monaten}} Monate. Das Berufsausbildungsverhältnis beginnt am {{contract.start_date}} und endet am {{contract.end_date}}.
(2) Besteht der/die Auszubildende vor Ablauf der Ausbildungszeit die Abschlussprüfung, endet das Berufsausbildungsverhältnis mit der Bekanntgabe des Ergebnisses durch den Prüfungsausschuss. Besteht er/sie die Abschlussprüfung nicht, verlängert sich das Berufsausbildungsverhältnis auf sein/ihr Verlangen bis zur nächstmöglichen Wiederholungsprüfung, höchstens um ein Jahr (§ 21 BBiG).
(3) Die Probezeit beträgt {{probezeit|Probezeit in Monaten (1 bis 4)}} Monate (§ 20 BBiG). Wird die Ausbildung während der Probezeit um mehr als ein Drittel dieser Zeit unterbrochen, verlängert sich die Probezeit um den Zeitraum der Unterbrechung.

## § 2 Ausbildungsstätte und Ausbildungsplan
(1) Die Ausbildung findet in {{ausbildungsstaette|Ausbildungsstätte (Betrieb, Anschrift)}} statt.
(2) Ausbildungsmaßnahmen außerhalb der Ausbildungsstätte (z. B. Abschnitte in einem Partnerbetrieb im Rahmen einer Verbundausbildung): {{massnahmen_extern|Maßnahmen außerhalb der Ausbildungsstätte (optional)}}
(3) Die Ausbildung erfolgt nach der Ausbildungsordnung und dem als Anlage beigefügten betrieblichen Ausbildungsplan (sachliche und zeitliche Gliederung). Ausbilder/in ist {{ausbilder|Name des Ausbilders / der Ausbilderin (mit AEVO)}}.
(4) Der/Die Auszubildende wird nicht als Leiharbeitnehmer/in an Dritte überlassen; ihm/ihr werden nur Aufgaben übertragen, die dem Ausbildungszweck dienen (§ 14 Abs. 3 BBiG).

## § 3 Pflichten des/der Ausbildenden
Der/Die Ausbildende verpflichtet sich insbesondere (§§ 14, 15 BBiG),
1. dafür zu sorgen, dass dem/der Auszubildenden die berufliche Handlungsfähigkeit vermittelt wird, die zum Erreichen des Ausbildungsziels erforderlich ist, und die Ausbildung planmäßig, zeitlich und sachlich gegliedert durchzuführen;
2. selbst auszubilden oder eine/n persönlich und fachlich geeignete/n Ausbilder/in ausdrücklich damit zu beauftragen;
3. Ausbildungsmittel, insbesondere Werkzeuge, Werkstoffe und Fachliteratur, die zur Berufsausbildung und zum Ablegen der Prüfungen erforderlich sind, kostenlos zur Verfügung zu stellen;
4. den/die Auszubildende/n zum Besuch der Berufsschule anzuhalten und dafür sowie für Prüfungen und Ausbildungsmaßnahmen außerhalb der Ausbildungsstätte freizustellen;
5. den/die Auszubildende/n zum Führen des Ausbildungsnachweises anzuhalten, ihm/ihr dafür Zeit während der Ausbildungszeit zu geben und den Ausbildungsnachweis regelmäßig durchzusehen;
6. den Vertrag unverzüglich nach Abschluss bei der zuständigen Stelle zur Eintragung anzumelden (§ 36 BBiG) und den/die Auszubildende/n rechtzeitig zu den Prüfungen anzumelden;
7. sich bei Minderjährigen die Bescheinigungen über die ärztlichen Untersuchungen nach §§ 32, 33 JArbSchG vorlegen zu lassen.

## § 4 Pflichten des/der Auszubildenden
Der/Die Auszubildende hat sich zu bemühen, die berufliche Handlungsfähigkeit zu erwerben, die zum Erreichen des Ausbildungsziels erforderlich ist (§ 13 BBiG). Er/Sie verpflichtet sich insbesondere, die übertragenen Aufgaben sorgfältig auszuführen, am Berufsschulunterricht, an Prüfungen und an Ausbildungsmaßnahmen teilzunehmen, den Weisungen der Ausbildenden und Ausbilder/innen zu folgen, die Betriebsordnung zu beachten, Werkzeuge und Einrichtungen pfleglich zu behandeln, über Betriebs- und Geschäftsgeheimnisse Stillschweigen zu wahren und den Ausbildungsnachweis zu führen. Eine Verhinderung (z. B. Krankheit) ist unverzüglich mitzuteilen; ab dem vierten Kalendertag ist eine ärztliche Feststellung vorzulegen bzw. die elektronische AU abrufbar zu machen.

## § 5 Ausbildungszeit und Berufsschule
(1) Die regelmäßige wöchentliche Ausbildungszeit beträgt {{contract.weekly_hours}} Stunden, die regelmäßige tägliche Ausbildungszeit {{taegliche_zeit|Regelmäßige tägliche Ausbildungszeit in Stunden}} Stunden. Für Jugendliche gelten die Grenzen des Jugendarbeitsschutzgesetzes (insbesondere höchstens 8 Stunden täglich und 40 Stunden wöchentlich, Fünf-Tage-Woche, grundsätzlich keine Nachtarbeit, keine Akkordarbeit).
(2) Der Berufsschulunterricht findet in der Regel an {{berufsschultage|Berufsschultage pro Woche}} Tag(en) pro Woche statt ({{berufsschule|Berufsschule (optional)}}). Berufsschulzeiten werden nach § 15 Abs. 2 BBiG auf die Ausbildungszeit angerechnet; ein Berufsschultag mit mehr als fünf Unterrichtsstunden von mindestens je 45 Minuten wird einmal in der Woche mit der durchschnittlichen täglichen Ausbildungszeit angerechnet.
(3) Eine über die regelmäßige Ausbildungszeit hinausgehende Beschäftigung wird besonders vergütet oder durch entsprechende Freizeit ausgeglichen (§ 17 Abs. 7 BBiG).

## § 6 Vergütung
(1) Der/Die Auszubildende erhält eine monatliche Ausbildungsvergütung (brutto):
1. Ausbildungsjahr: {{verguetung_1|Vergütung 1. Ausbildungsjahr (z. B. 724,00 EUR)}}
2. Ausbildungsjahr: {{verguetung_2|Vergütung 2. Ausbildungsjahr}}
3. Ausbildungsjahr: {{verguetung_3|Vergütung 3. Ausbildungsjahr oder „entfällt“}}
4. Ausbildungsjahr: {{verguetung_4|Vergütung 4. Ausbildungsjahr oder „entfällt“}}
(2) Die Vergütung ist angemessen (§ 17 Abs. 1 und 4 BBiG), liegt nicht unter der Mindestvergütung nach § 17 Abs. 2 BBiG für das Jahr des Ausbildungsbeginns und steigt mit fortschreitender Berufsausbildung mindestens jährlich an.
(3) Die Vergütung für den laufenden Kalendermonat wird spätestens am letzten Arbeitstag des Monats auf ein vom/von der Auszubildenden benanntes Konto gezahlt (§ 18 Abs. 2 BBiG). Sie wird fortgezahlt für die Zeit der Freistellung (Berufsschule, Prüfungen, Maßnahmen außerhalb der Ausbildungsstätte), bei unverschuldeter Krankheit bis zur Dauer von sechs Wochen sowie in den übrigen Fällen des § 19 BBiG.
(4) Das Mindestlohngesetz findet auf das Berufsausbildungsverhältnis keine Anwendung (§ 22 Abs. 3 MiLoG).

## § 7 Urlaub
Der/Die Auszubildende erhält Urlaub nach dem Jugendarbeitsschutzgesetz bzw. dem Bundesurlaubsgesetz, mindestens {{contract.vacation_days}} Arbeitstage pro Kalenderjahr. Der Urlaub soll in der Zeit der Berufsschulferien erteilt und genommen werden.

## § 8 Kündigung
(1) Während der Probezeit kann das Berufsausbildungsverhältnis von beiden Seiten jederzeit ohne Einhalten einer Kündigungsfrist gekündigt werden.
(2) Nach der Probezeit kann es nur gekündigt werden a) aus einem wichtigen Grund ohne Einhalten einer Kündigungsfrist, b) von dem/der Auszubildenden mit einer Frist von vier Wochen, wenn er/sie die Berufsausbildung aufgeben oder sich für eine andere Berufstätigkeit ausbilden lassen will (§ 22 Abs. 2 BBiG).
(3) Die Kündigung muss schriftlich und nach der Probezeit unter Angabe der Kündigungsgründe erfolgen (§ 22 Abs. 3 BBiG). Eine Kündigung aus wichtigem Grund ist unwirksam, wenn die zugrunde liegenden Tatsachen dem/der Kündigungsberechtigten länger als zwei Wochen bekannt sind (§ 22 Abs. 4 BBiG).
(4) Vor Anrufung des Arbeitsgerichts ist der Schlichtungsausschuss der zuständigen Stelle anzurufen, soweit ein solcher besteht (§ 111 Abs. 2 ArbGG).

## § 9 Zeugnis und Weiterbeschäftigung
(1) Bei Beendigung des Berufsausbildungsverhältnisses erhält der/die Auszubildende ein schriftliches Zeugnis (§ 16 BBiG).
(2) Wird der/die Auszubildende im Anschluss an das Berufsausbildungsverhältnis beschäftigt, ohne dass hierüber ausdrücklich etwas vereinbart worden ist, gilt ein Arbeitsverhältnis auf unbestimmte Zeit als begründet (§ 24 BBiG). Vereinbarungen über eine Weiterbeschäftigung können erst in den letzten sechs Monaten des Berufsausbildungsverhältnisses getroffen werden (§ 12 Abs. 1 BBiG).

## § 10 Sonstige Vereinbarungen
(1) Nichtig sind Vereinbarungen über Vertragsstrafen, über eine Entschädigung für die Berufsausbildung sowie über den Ausschluss oder die Beschränkung von Schadensersatzansprüchen (§ 12 BBiG).
(2) Auf das Berufsausbildungsverhältnis anzuwendende Tarifverträge, Betriebs- oder Dienstvereinbarungen: {{tarif_hinweis|Hinweis auf Tarifverträge / Betriebsvereinbarungen, z. B. „keine“}}
(3) Der Ausbildungsnachweis wird {{nachweis_form|Form des Ausbildungsnachweises: schriftlich oder elektronisch}} geführt.
(4) {{besondere_vereinbarungen|Besondere Vereinbarungen (optional)}}

Anlage: Betrieblicher Ausbildungsplan (sachliche und zeitliche Gliederung)

{{company.address}}, den {{today}}

______________________________          ______________________________
Ausbildende/r                                       Auszubildende/r ({{employee.name}})

______________________________
Gesetzliche/r Vertreter/in (bei Minderjährigen beide Elternteile, soweit gemeinsam sorgeberechtigt)
""",
    },
]

# ── Hinweise und Einladungen, die das Gesetz oder die Rechtsprechung verlangt (owner, 2026-12-27) ─────────────────────────
# Quellen, geprüft am 27.12.2026: BUrlG § 7 Abs. 3 mit BAG 19.02.2019 – 9 AZR 423/16; SGB IX § 167 Abs. 2 mit BAG 20.11.2014 –
# 2 AZR 755/13 und 15.12.2022 – 2 AZR 162/22; SchwarzArbG §§ 2a, 8 Abs. 2 und 5.
_BRIEFKOPF = """{{company.name}}
{{company.address}}

An {{employee.name}} (Personalnummer {{employee.emp_no}})
{{employee.address}}

Datum: {{today}}

Guten Tag {{employee.name}},"""

TEMPLATES += [
    {
        "code": "URLAUBSHINWEIS",
        "name": "Hinweis auf offenen Urlaub（年假提醒）",
        "category": "other",
        "language": "de",
        "description": "每年 1 月（入职当年在入职时）发给每个员工，10 月给还有剩余的人再发一次。必须写清这个人今年有几天、请他及时申请、不申请年底作废；"
                       "没有这样告知，年假不会过期（BAG 19.02.2019 – 9 AZR 423/16）。天数由系统按年假账户带出，发出前请核对。" + LEGAL_NOTE,
        "body": """# Hinweis auf Ihren Urlaub im Kalenderjahr {{urlaubsjahr|Kalenderjahr}}

""" + _BRIEFKOPF + """

wir informieren Sie über Ihren Urlaub im Kalenderjahr {{urlaubsjahr|Kalenderjahr}} (Stand {{today}}):

Urlaubsanspruch für {{urlaubsjahr|Kalenderjahr}}: **{{urlaub_anspruch|Urlaubsanspruch dieses Jahres (Tage)}} Arbeitstage**
Aus dem Vorjahr übertragen: **{{urlaub_uebertrag|Übertragene Tage aus dem Vorjahr (keine: 0)}} Arbeitstage**
Bereits genommen oder genehmigt: {{urlaub_genommen|Genommene und genehmigte Tage}} Arbeitstage
Noch offen: **{{urlaub_offen|Noch offene Tage insgesamt}} Arbeitstage**

## Bitte beantragen Sie Ihren Urlaub rechtzeitig
Wir fordern Sie auf, Ihren offenen Urlaub so rechtzeitig zu beantragen, dass Sie ihn bis zum **31.12.{{urlaubsjahr|Kalenderjahr}}** vollständig nehmen können. Aus dem Vorjahr übertragene Tage nehmen Sie bitte bis zum **31.03.{{urlaubsjahr|Kalenderjahr}}**. Den Antrag stellen Sie in der Mitarbeiter-App oder bei der Personalabteilung.

## Was geschieht, wenn Sie den Urlaub nicht beantragen
Urlaub, den Sie in diesem Jahr nehmen könnten, aber trotz dieses Hinweises nicht beantragen, **verfällt mit Ablauf des 31.12.{{urlaubsjahr|Kalenderjahr}}**. Aus dem Vorjahr übertragene Tage verfallen mit Ablauf des 31.03.{{urlaubsjahr|Kalenderjahr}}.
Auf das nächste Jahr wird Urlaub nur übertragen, wenn dringende betriebliche Gründe oder Gründe in Ihrer Person (zum Beispiel eine Erkrankung) dies rechtfertigen. Er muss dann in den ersten drei Monaten des nächsten Jahres genommen werden (§ 7 Abs. 3 BUrlG).

Konnten Sie Urlaub nicht nehmen, weil wir einen Antrag abgelehnt haben oder weil Sie arbeitsunfähig waren, melden Sie sich bitte bei uns. Das gilt auch, wenn Sie eine der Zahlen für falsch halten.

Mit freundlichen Grüßen

______________________________
{{company.name}}
{{company.representative}}

Erhalten am: ______________     Unterschrift: ______________________
""",
    },
    {
        "code": "AUSWEISHINWEIS",
        "name": "Hinweis: Ausweis mitführen, § 2a SchwarzArbG（随身带证件的书面告知）",
        "category": "other",
        "language": "de",
        "description": "每个员工第一天开工前书面交给本人并签收，整个在职期间保存，海关检查时马上拿出来（SchwarzArbG § 2a Abs. 2）。没登记的新人第一次打卡会被拒。"
                       "公司漏了最多罚 1,000 €，员工不带证件最多罚 5,000 €（§ 8）。第二页附中文和英文翻译，方便本人看懂。" + LEGAL_NOTE,
        "body": """# Hinweis: Ausweis mitführen (§ 2a SchwarzArbG)

""" + _BRIEFKOPF + """

Sie arbeiten in einem Wirtschaftsbereich, für den das Schwarzarbeitsbekämpfungsgesetz (SchwarzArbG) besondere Regeln vorsieht: **{{branche|Wirtschaftsbereich nach § 2a Abs. 1 SchwarzArbG}}**.

## Ihre Pflicht
Sie sind gesetzlich verpflichtet, bei der Arbeit immer eines dieser Dokumente bei sich zu haben und den Behörden der Zollverwaltung sowie den nach Landesrecht zuständigen Behörden auf Verlangen vorzulegen (§ 2a Abs. 1 und 3 SchwarzArbG): **Personalausweis, Pass, Passersatz oder Ausweisersatz.**

Führerschein, Gesundheitskarte, Firmenausweis, eine Kopie oder ein Foto auf dem Handy reichen nicht aus. Haben Sie einen Aufenthaltstitel, führen Sie ihn bitte zusätzlich mit.

## Folgen eines Verstoßes
Wer das Dokument nicht mitführt oder nicht rechtzeitig vorlegt, handelt ordnungswidrig. Es droht eine Geldbuße bis zu 5.000 Euro (§ 8 Abs. 2 Nr. 1 und Abs. 5 SchwarzArbG).

Ist Ihr Dokument abgelaufen, verloren oder gestohlen, melden Sie sich bitte sofort bei der Personalabteilung.
Wir bewahren diesen Hinweis für die Dauer Ihrer Tätigkeit auf und legen ihn den Behörden auf Verlangen vor.

______________________________
{{company.name}}
{{company.representative}}

**Empfangsbestätigung:** Ich habe diesen Hinweis vor Beginn meiner Arbeit schriftlich erhalten und verstanden.

Datum: ______________     Unterschrift ({{employee.name}}): ______________________________

---

# Übersetzung – 翻译 – Translation

Nur zur Information. Verbindlich ist der deutsche Text auf der ersten Seite.

## 中文
你工作的行业受《打击非法用工法》（SchwarzArbG）第 2a 条约束。工作时必须随身带着身份证、护照、护照替代证件或身份证替代证件的原件，海关和州主管机关检查时要出示。驾照、医保卡、工牌、复印件或手机照片不算。有居留许可的，请一起带上。
没带或不及时出示，最多可罚 5,000 欧元。证件过期、丢失或被偷，请马上告诉人事。
请在第一页签名，确认开工前已经收到这份书面告知。

## English
You work in an industry covered by section 2a of the German Act to Combat Undeclared Work (SchwarzArbG). At work you must always carry your original identity card, passport, passport substitute or identity card substitute and show it to the customs authorities and the competent state authorities on request. A driving licence, health card, company badge, copy or photo on your phone is not enough. If you have a residence permit, please carry it as well.
If you do not carry the document or do not show it in time, you may be fined up to 5,000 euros. If your document has expired or was lost or stolen, please tell HR at once.
Please sign the first page to confirm that you received this written notice before starting work.
""",
    },
    {
        "code": "BEM_EINLADUNG",
        "name": "Einladung zum BEM-Gespräch（长病假后的重返岗位谈话邀请）",
        "category": "other",
        "language": "de",
        "description": "12 个月内病假合计超过 6 周必须邀请（SGB IX § 167 Abs. 2），本人可以不接受。信里不写诊断，也不问诊断。只下载寄给本人，"
                       "单独放 BEM 档案，系统不让存进一般人事档案；寄出后在智能体的那件事里登记「已发出邀请」。" + LEGAL_NOTE,
        "body": """# Einladung zum Betrieblichen Eingliederungsmanagement (BEM)

**Persönlich – vertraulich**

""" + _BRIEFKOPF + """

Sie waren in den vergangenen zwölf Monaten insgesamt länger als sechs Wochen arbeitsunfähig. In diesem Fall bietet der Arbeitgeber ein Betriebliches Eingliederungsmanagement (BEM) nach § 167 Abs. 2 SGB IX an. Dazu laden wir Sie herzlich ein.

## Worum es geht
Wir möchten gemeinsam mit Ihnen klären, wie Ihre Arbeitsunfähigkeit möglichst überwunden werden kann, mit welchen Leistungen oder Hilfen erneuter Arbeitsunfähigkeit vorgebeugt und wie Ihr Arbeitsplatz erhalten werden kann.
Das Gespräch ist ergebnisoffen. Jeder sinnvolle Vorschlag wird geprüft, auch Ihre eigenen. Möglich sind zum Beispiel: Änderungen am Arbeitsplatz oder an den Arbeitsmitteln, andere Aufgaben, andere Arbeitszeiten, eine stufenweise Wiedereingliederung oder Leistungen der Krankenkasse, der Rentenversicherung oder des Integrationsamtes (Inklusionsamtes).

## Ihre Teilnahme ist freiwillig
Sie entscheiden selbst, ob Sie teilnehmen. Eine Zustimmung können Sie jederzeit ohne Angabe von Gründen für die Zukunft zurücknehmen.
Sie müssen uns **keine Diagnose** und keine Krankheitsursache nennen.
Eine Ablehnung ist keine Pflichtverletzung. Bitte beachten Sie aber: Käme es später zu einer krankheitsbedingten Kündigung, könnte sich der Arbeitgeber darauf berufen, dass er Ihnen ein BEM angeboten hat.

## Wer am Gespräch teilnimmt
Für den Arbeitgeber: {{bem_person|Zuständige Person für das BEM (Name, Funktion)}}
Nur wenn Sie einverstanden sind: der Betriebsrat, die Schwerbehindertenvertretung (jeweils soweit vorhanden), die Betriebsärztin oder der Betriebsarzt, die Rehabilitationsträger und das Integrationsamt (Inklusionsamt).
Sie können zusätzlich eine **Vertrauensperson Ihrer Wahl** mitbringen, auch von außerhalb des Betriebs.

## Ablauf
1. Erstgespräch: Wir erklären das Verfahren und klären, was Sie sich wünschen.
2. Gemeinsam suchen wir nach passenden Maßnahmen.
3. Vereinbarte Maßnahmen werden umgesetzt und nach einiger Zeit zusammen überprüft.
4. Das BEM endet, wenn das Ziel erreicht ist, keine weiteren Maßnahmen in Frage kommen oder Sie es beenden möchten.

## Welche Daten wir verarbeiten
**Welche:** Ihren Namen, Ihre Kontaktdaten, Beginn und Ende Ihrer Arbeitsunfähigkeiten in den letzten zwölf Monaten, Ihre Antwort auf dieses Schreiben, Angaben, die Sie im Gespräch freiwillig machen (zum Beispiel, welche Tätigkeiten Ihnen schwerfallen), und die vereinbarten Maßnahmen.
**Wofür:** ausschließlich für das BEM, nicht für Leistungs- oder Verhaltenskontrollen.
**Wer sie sieht:** nur die oben genannte Person des Arbeitgebers und die Personen, deren Teilnahme Sie zustimmen. An andere Stellen geben wir Angaben zu Ihrer Gesundheit nur mit Ihrer ausdrücklichen Einwilligung weiter.
**Wo und wie lange:** in einer eigenen BEM-Akte, getrennt von der Personalakte. Gelöscht wird sie {{bem_loeschung|Löschfrist der BEM-Akte}}. In der Personalakte steht nur, dass und wann ein BEM angeboten, angenommen oder abgelehnt und beendet wurde.
**Rechtsgrundlage:** § 167 Abs. 2 SGB IX in Verbindung mit Art. 6 Abs. 1 Buchst. c und Art. 9 Abs. 2 Buchst. b DSGVO, § 26 Abs. 3 BDSG; soweit Sie einwilligen, Art. 9 Abs. 2 Buchst. a DSGVO. Das BEM hängt nicht davon ab, dass Sie eine gesonderte Datenschutzerklärung unterschreiben.
**Ihre Rechte:** Auskunft, Berichtigung, Löschung, Einschränkung der Verarbeitung, Widerspruch, Widerruf einer Einwilligung für die Zukunft und Beschwerde bei der Datenschutzaufsichtsbehörde. Datenschutzkontakt: {{datenschutz_kontakt|Datenschutzbeauftragte/r oder Datenschutzkontakt (Name, E-Mail)}}

## Ihre Antwort
Bitte schicken Sie uns die Rückmeldung auf der nächsten Seite bis zum **{{rueckmeldung_bis|Rückmeldung bis (Datum)}}**. Wenn wir nichts von Ihnen hören, werten wir das nicht als Zustimmung; wir fragen dann noch einmal nach.
Fragen beantwortet Ihnen gern: {{bem_kontakt|Ansprechpartner für Rückfragen (Name, Telefon, E-Mail)}}

Mit freundlichen Grüßen

______________________________
{{company.name}}
{{company.representative}}

---

# Rückmeldung zum Betrieblichen Eingliederungsmanagement (BEM)

**Vertraulich** – bitte zurück an: {{bem_person|Zuständige Person für das BEM (Name, Funktion)}}, bis zum {{rueckmeldung_bis|Rückmeldung bis (Datum)}}

Name: {{employee.name}} (Personalnummer {{employee.emp_no}})

[   ]  Ja, ich möchte am BEM teilnehmen.

[   ]  Ich möchte zuerst nur ein unverbindliches Informationsgespräch.

[   ]  Nein, ich möchte zurzeit nicht teilnehmen.

**Wenn Sie teilnehmen:** Wer soll dabei sein? (freiwillig, mehrere möglich)

[   ]  Betriebsrat

[   ]  Schwerbehindertenvertretung

[   ]  Betriebsärztin / Betriebsarzt

[   ]  Vertrauensperson meiner Wahl: ________________________________________

Terminwunsch: ____________________     Telefon: ____________________

Ich weiß, dass die Teilnahme freiwillig ist und dass ich meine Zustimmung jederzeit für die Zukunft zurücknehmen kann.

Ort, Datum: ____________________     Unterschrift: ______________________________
""",
    },
]
