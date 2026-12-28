"""外部顾问类别与合规必须项的预置清单（每次启动只补还没有的；行政的修改不会被覆盖。法律变了要改默认文字的，见文末 SUPERSEDED）。

⚠ 法律依据和期限是概要，具体以顾问意见和主管机关通知为准。"""

# 类别：名称、德文、去哪找、筛选问题、危险信号
ADVISOR_CATEGORIES = {
    "tax": {
        "label": "税务师", "de": "Steuerberater/in",
        "find": [
            ["DATEV 顾问搜索（可按「工资」「派遣」筛选）", "https://www.smartexperts.de"],
            ["德国税务师协会 DStV 的税务师查询", "https://www.dstv.de"],
            ["所在地区税务师公会（Steuerberaterkammer）官网的查询", ""],
            ["德国中国商会（CHKD）服务网络：会中文的顾问", ""],
        ],
        "questions": [
            ["clients", "现在服务几家派遣、物流或仓储公司？"],
            ["payroll_volume", "每月处理多少份工资单？用 DATEV LODAS 吗？能直接导入我们系统导出的 LODAS 文件吗？"],
            ["deadline", "每月几号能出工资单？延误怎么处理？"],
            ["audits", "处理过社保稽查（DRV）、工资税稽查吗？稽查时是否代表我们出面、怎么收费？"],
            ["gobd", "能帮我们写 GoBD 流程说明文档（现金账、电子系统）吗？"],
            ["fees", "按什么计费（每份工资单 / 包月 / 按 StBVV）？年度预计费用？"],
        ],
        "red_flags": ["没有工资业务或只接简单工资单", "不用 DATEV 或不能接收导出文件", "报价不写清楚包含哪些服务"],
    },
    "labor_law": {
        "label": "劳动法律师", "de": "Fachanwalt/-anwältin für Arbeitsrecht",
        "find": [
            ["德国律师协会 DAV 的律师查询（按专科、城市）", "https://anwaltauskunft.de"],
            ["联邦律师公会的官方律师名录（BRAK）", "https://www.brak.de"],
        ],
        "questions": [
            ["aueg", "做过派遣（AÜG）业务吗？处理过派遣许可、劳动局检查吗？"],
            ["werkvertrag", "能审核承揽和派遣的界定吗？包括去现场看我们的组长指挥流程，而不只是看合同？"],
            ["fks", "处理过海关反黑工（FKS）检查吗？"],
            ["templates", "能审核并维护我们的合同模板（派遣、固定月薪 + Zeitkonto、随叫随到、短期用工、Minijob）吗？"],
            ["response", "紧急情况（检查、解约、诉讼）多快能回复？"],
            ["fees", "小时费率？有没有包月顾问方案？"],
        ],
        "red_flags": ["不是劳动法专科律师", "没有派遣行业经验", "只看合同不看现场流程"],
    },
    "immigration_law": {
        "label": "外国人法律师", "de": "Fachanwalt/-anwältin für Migrationsrecht",
        "find": [
            ["德国律师协会 DAV 的律师查询（专科：Migrationsrecht）", "https://anwaltauskunft.de"],
            ["联邦律师公会的官方律师名录（BRAK）", "https://www.brak.de"],
        ],
        "questions": [
            ["beschv", "非欧盟员工哪些可以做派遣、哪些不行（《就业条例》§ 40）？"],
            ["check", "能给我们一份雇用前核查居留和工作许可的清单吗？"],
            ["procedures", "能代办工作许可、延期吗？和外国人管理局打交道多快？"],
        ],
        "red_flags": ["不清楚派遣对外国人的限制"],
    },
    "data_protection": {
        "label": "外部数据保护官", "de": "externe/r Datenschutzbeauftragte/r",
        "find": [
            ["数据保护协会 GDD", "https://www.gdd.de"],
            ["数据保护官职业协会 BvD", "https://www.bvdnet.de"],
        ],
        "questions": [
            ["experience", "服务过有员工 App、打卡定位、WhatsApp 沟通的公司吗？"],
            ["deliverables", "包含哪些：处理活动清单、员工数据保护告知书、数据处理协议审核、培训？"],
            ["incidents", "发生数据泄露时多快响应？"],
            ["fees", "月费多少？包含多少小时？"],
        ],
        "red_flags": ["只卖模板不做实际审核"],
    },
    "safety": {
        "label": "安全专员", "de": "Fachkraft für Arbeitssicherheit (Sifa)",
        "find": [
            ["你们的工伤保险机构（派遣一般 VBG，仓储物流一般 BGHW）的建议和服务机构名单", "https://www.vbg.de"],
            ["仓储物流工伤保险机构 BGHW", "https://www.bghw.de"],
            ["劳动安全专业协会 VDSI", "https://www.vdsi.de"],
        ],
        "questions": [
            ["logistics", "服务过仓储、卸柜、叉车作业的公司吗？"],
            ["aueg", "派遣员工在客户现场时，怎么和客户分工（工位检查、培训）？"],
            ["hours", "按工伤保险机构的规定，我们每年的服务时数是多少？怎么计费？"],
            ["container", "能帮我们定熏蒸集装箱开柜前检测和通风的流程吗？"],
            ["combo", "能和企业医生一起提供（一个合同）吗？"],
        ],
        "red_flags": ["不去现场", "不能说明服务时数怎么算"],
    },
    "occupational_medicine": {
        "label": "企业医生", "de": "Betriebsärztin / Betriebsarzt",
        "find": [
            ["德国企业医生协会 VDBW 的企业医生查询", "https://www.vdbw.de"],
            ["你们的工伤保险机构推荐的服务机构", "https://www.dguv.de"],
        ],
        "questions": [
            ["vorsorge", "能做夜班、重体力搬运等职业体检吗？体检地点离仓库多远？"],
            ["languages", "能用员工的语言沟通吗（或接受翻译）？"],
            ["fees", "按小时还是按人头包年？"],
        ],
        "red_flags": ["体检地点太远、预约等太久"],
    },
    "insurance": {
        "label": "保险经纪", "de": "Versicherungsmakler/in (Logistik / Zeitarbeit)",
        "find": [
            ["德国保险中介登记查询（核实经纪人登记号）", "https://www.vermittlerregister.info"],
            ["保险中介协会 BVK", "https://www.bvk.de"],
        ],
        "questions": [
            ["logistics", "服务过仓储物流和派遣公司吗？"],
            ["coverage", "营业责任险是否包含派遣业务和在客户场地的损坏？仓储货物（客户货物）损失怎么保？"],
            ["claims", "出险时谁负责理赔沟通？"],
            ["market", "会比较几家保险公司？"],
        ],
        "red_flags": ["在中介登记里查不到", "只推一家保险公司的产品"],
    },
    "accident_insurance": {
        "label": "工伤保险机构", "de": "Berufsgenossenschaft (VBG / BGHW)",
        "find": [["德国法定工伤保险总会 DGUV（查你们属于哪家）", "https://www.dguv.de"],
                 ["VBG（派遣行业）", "https://www.vbg.de"], ["BGHW（仓储物流）", "https://www.bghw.de"]],
        "questions": [["membership", "我们登记在哪家、按什么风险等级缴费？"],
                      ["training", "安全员、急救员、消防助理员的培训怎么报名？"]],
        "red_flags": [],
    },
    "association": {
        "label": "行业协会", "de": "Gesamtverband der Personaldienstleister (GVP)",
        "find": [["GVP 官网", "https://personaldienstleister.de"]],
        "questions": [["services", "请书面列出会员服务：法律和集体合同咨询范围、是否含诉讼代理、举报渠道服务、培训"],
                      ["fee", "我们的会费：基础会费加分支机构数，第一年有没有优惠？"]],
        "red_flags": [],
    },
    "whistleblower": {
        "label": "举报渠道", "de": "Interne Meldestelle / Ombudsperson (HinSchG)",
        "find": [["GVP 给会员的监察员服务（如加入）", "https://personaldienstleister.de"],
                 ["律所提供的外部监察员服务（劳动法律师可推荐）", ""],
                 ["联邦外部举报机构（员工也可以直接向它举报）", "https://www.bundesjustizamt.de"]],
        "questions": [["languages", "员工可以用哪些语言举报？匿名吗？"],
                      ["process", "多久确认收到（法定 7 天内）、多久答复（3 个月内）？"]],
        "red_flags": [],
    },
}

# (code, category, title, legal_basis, frequency, owner_dept, advisor_category, applies_if, how_to, evidence, sources, due)
# due: None / ("monthly", day) / ("yearly", month, day) / ("semiannual", [(month, day), (month, day)]) / ("date", y, m, d)
OBLIGATIONS = [
    # ── 财税 ────────────────────────────────────────────────────────────────
    ("TAX_PAYROLL_MONTHLY", "tax", "每月工资核算、工资税申报、社保缴费（税务师代办）",
     "EStG § 41a；SGB IV § 23、§ 28f", "monthly", "fin", "tax", None,
     "每月在系统「工资月」生成并锁定，导出 LODAS 交税务师；工资税申报次月 10 日前，社保缴费按健康保险机构的截止日（月底前几个工作日）——具体日期以税务师为准。",
     "税务师回执、工资税申报回执、社保缴费证明、工资条签发记录", "系统：财务中心 › 工资月 / DATEV；ELSTER：https://www.elster.de", ("monthly", 10)),
    ("TAX_VAT_MONTHLY", "tax", "增值税预申报", "UStG § 18", "monthly", "fin", "tax", None,
     "税务师根据账单和费用凭证申报；如有延期申报许可（Dauerfristverlängerung），截止日顺延一个月。",
     "预申报回执", "系统：财务中心 › DATEV / 税务；ELSTER：https://www.elster.de", ("monthly", 10)),
    ("TAX_ANNUAL", "tax", "年度财务报表、企业税申报、公开披露", "HGB §§ 242, 325；KStG；GewStG", "yearly", "fin", "tax", None,
     "税务师编制年报和申报；年报须在财年结束后 12 个月内在企业登记平台公开。按规模判断是否需要审计（小型公司一般不需要）。",
     "年报、申报回执、公开披露确认", "企业登记平台：https://www.unternehmensregister.de", ("yearly", 12, 31)),
    ("TAX_GOBD_DOC", "tax", "GoBD 流程说明文档（现金账、HR / WMS / 财务系统）", "AO §§ 145 ff.；GoBD", "yearly", "fin", "tax", None,
     "以系统里的说明文档（docs/财务操作说明.md 等）为基础，请税务师整理成流程说明文档；系统或流程有大变化时更新。",
     "流程说明文档（带版本和日期）", "税务师；系统 docs 目录", None),
    ("TAX_CLEARANCE", "tax", "无欠税、无欠社保证明（客户要的）", "MiLoG § 13、AEntG § 14（客户的连带责任）", "quarterly", "fin", "tax",
     "客户要求时", "向税务局申请无欠税证明，向各健康保险机构和工伤保险机构申请无欠缴证明，按季度更新后发给客户。",
     "各证明 PDF（带日期）", "税务局、健康保险机构、工伤保险机构", None),
    ("TAX_AUDIT_READY", "tax", "社保稽查（约每 4 年）和工资税稽查的准备", "SGB IV § 28p；EStG § 42f", "event", "fin", "tax", None,
     "收到通知后：立刻转税务师；准备工资数据、工时记录（系统可导出）、合同、临时工申报。",
     "稽查通知、结论", "系统导出：工时记录、工资条、临时工 70 天页面", None),
    ("PAYROLL_E_RECORDS", "tax", "工资资料电子化保存（社保稽查用）", "BVV § 8；SGB IV § 28p Abs. 6a", "once", "fin", "tax", None,
     "工资资料和附件（合同、申报、证明）以后要以电子形式保存，社保稽查也走电子数据。豁免原定到 2026 年底，已决定延到 2027 年底，但到 2026-12-21 还没正式公布："
     "请税务师确认；没公布就向养老保险稽查部门书面申请豁免。", "税务师的确认或豁免申请和答复", "税务师；https://www.deutsche-rentenversicherung.de", ("date", 2027, 1, 15)),
    ("TAX_CASH_REVIEW", "tax", "现金账月度复核", "AO § 146；GoBD", "monthly", "fin", "tax", None,
     "每月看现金账：每天都日结了吗、差异都写了原因吗、收据齐不齐；导出 CSV 给税务师。",
     "现金账 CSV、点钞记录", "系统：财务 › 现金账", ("monthly", 5)),
    # ── 劳动法 / 派遣 ─────────────────────────────────────────────────────────
    ("AUEG_PERMIT", "labor_law", "派遣许可（前 3 年每年续，之后可转无期限）", "AÜG §§ 1, 2", "yearly", "hr", "labor_law",
     "做派遣业务", "到期前 3 个月向劳动局申请延期；地址、负责人变化要报告。从 2027 年起走劳动局的在线平台（Fachportal），"
     "纸质申请只收到 2027 年底。", "许可证、延期申请回执",
     "联邦劳动局（派遣许可）：https://www.arbeitsagentur.de", None),
    ("AUEG_NOTIFY_CHANGES", "labor_law", "向劳动局报告变更（分支机构、管理层）", "AÜG § 7", "event", "admin", "labor_law",
     "做派遣业务", "开设、迁移、关闭做派遣的分支机构要**事先**报告；更换负责人（总经理）从 2027 年起也要**事先**报告；劳动局要求时提供资料。"
     "（旧的「每半年报统计」规定已于 2017 年取消。）", "报告回执", "联邦劳动局：https://www.arbeitsagentur.de", None),
    ("AUEG_CONTRACTS", "labor_law", "派遣合同：明确写明是派遣、派遣前写明员工姓名", "AÜG § 1 Abs. 1 S. 5–6、§ 12", "event", "hr", "labor_law",
     "每次派遣前", "和客户的合同必须明确写「派遣」，并在派遣开始前书面写明派哪些员工；否则可能被认定为客户直接雇用。",
     "客户派遣合同、派遣员工名单（带日期）", "劳动法律师；系统：客户合同与工作包、驻场编制", None),
    ("WERKVERTRAG_REVIEW", "labor_law", "承揽和派遣的界定复核", "AÜG § 1；BGB § 631", "yearly", "ops", "labor_law",
     "有承揽项目", "律师每年审一次客户合同和现场流程：由我们的组长指挥、客户不直接管工人、按结果结算。",
     "律师意见书、现场检查记录", "劳动法律师", None),
    ("CONTRACT_TEMPLATES", "labor_law", "劳动合同模板审核", "NachwG；TzBfG；BGB §§ 305 ff.", "yearly", "hr", "labor_law", None,
     "把系统「文书模板」里的合同交律师审核，修改后在系统更新模板（版本号自动加 1）。", "律师审核记录", "系统：文书模板", None),
    ("SUBCONTRACTOR_DOCS", "labor_law", "分包商 / 供应商证明材料", "MiLoG § 13；AEntG § 14；AÜG", "quarterly", "fin", "labor_law",
     "使用分包商或其他派遣公司", "收齐：派遣许可（如派遣）、无欠税和无欠社保证明、最低工资承诺书；过期的停止结算。",
     "各证明 PDF（带日期）", "系统：供应商；劳动法律师出清单", None),
    ("WHISTLEBLOWER", "whistleblower", "内部举报渠道", "HinSchG §§ 12, 16, 17", "yearly", "admin", "whistleblower",
     "员工 50 人以上", "设立渠道（GVP 会员服务或外部监察员），告诉全体员工怎么举报；7 天内确认收到，3 个月内答复。",
     "渠道合同、员工告知记录、处理记录（保密保存）", "GVP；外部监察员；联邦外部举报机构：https://www.bundesjustizamt.de", None),
    ("ENTRY_STATUTORY", "labor_law", "新员工入职的法定手续", "SGB IV § 28a Abs. 4；SchwarzArbG § 2a；AÜG § 11 Abs. 2", "event", "hr", "labor_law",
     "每个新员工", "最晚开工时做完即时申报（Sofortmeldung），物流、运输、清洁行业都要；开工前书面告知随身带证件并签收；派遣员工签合同时给劳动局的说明书。"
     "系统在「入职任务」里列出；即时申报或证件告知没登记，新人第一次打卡会被拒。证件告知用文书模板 AUSWEISHINWEIS，签收后人事或驻仓经理登记。", "申报回执、签收的告知书、说明书签收", "税务师（申报）；系统：人事管理 › 入职任务", None),
    ("ID_NOTICE_ALL", "labor_law", "在职员工补齐「随身带证件」书面告知", "SchwarzArbG § 2a Abs. 2", "once", "hr", "labor_law", None,
     "检查每个在职员工的档案：没有签过书面告知的补一份（文书模板 AUSWEISHINWEIS，附中文、英文翻译），保存好，海关检查时要能马上拿出来。",
     "每人一份签收的告知书", "海关（反黑工）：https://www.zoll.de", ("date", 2027, 1, 31)),
    ("AUEG_ASSIGNMENT_NOTICE", "labor_law", "每次派遣前告诉员工去哪家客户", "AÜG § 11 Abs. 2, 2a", "event", "hr", "labor_law",
     "做派遣业务", "每次派到客户那里之前，用文字告诉员工客户的公司名称和地址，没有例外；漏一次最多罚 2,000 €。系统在保存派遣时自动发 App 消息，"
     "发不出的（没账号、客户没地址）会提醒；没账号的打印给本人签收，在「驻场编制 › 派遣通知」登记。"
     "合同不是专门为派遣签的，还要说明「这次是作为派遣员工」。劳动局说明书可以发电子版，要是最新版，本人要求时给母语版。（2027-01-01 起的新文本已公布：BGBl. 2026 I Nr. 411。请律师确认 App 消息算 Textform）",
     "系统：驻场编制 › 派遣通知（原文、日期、已读）；签收的纸质通知", "联邦劳动局说明书：https://www.arbeitsagentur.de；劳动法律师", None),
    ("TIME_RECORDS", "labor_law", "工时记录抽查：每天开始、结束、时长，7 天内记好，保存 2 年", "ArbZG § 16 Abs. 2；MiLoG § 17；AÜG § 17c", "quarterly", "hr", "labor_law", None,
     "每季度抽查几个仓库：有没有人上班没记录、有没有超过 7 天才补的。系统停用时用纸质表照样每天记，恢复后补录。记录照实保留，不许改成合规的样子。",
     "抽查记录", "系统：工时记录、智能体 › 合规智能体", ("date", 2027, 1, 31)),
    ("VACATION_NOTICE", "labor_law", "年初书面告知每人剩余年假", "BUrlG § 7；BAG 19.02.2019 – 9 AZR 423/16", "yearly", "hr", "labor_law", None,
     "1 月底前用文字告诉每个员工：今年有几天、去年结转几天、请在年内休完，不休会作废。没有告知的，年假不会过期，几年后离职时还要折成钱。"
     "用文书模板 URLAUBSHINWEIS，天数由系统带出，发出前核对。",
     "发出的告知（每人、带日期）", "系统：文书模板 URLAUBSHINWEIS；劳动法律师（审模板）", ("yearly", 1, 31)),
    ("VACATION_REMINDER", "labor_law", "秋季提醒还没休完的年假", "BUrlG § 7", "yearly", "hr", "labor_law", None,
     "10 月初给还有剩余年假的员工再发一次文字提醒（文书模板 URLAUBSHINWEIS），写清剩几天；想休但因为业务没批的，记下来并允许结转到次年 3 月底。",
     "发出的提醒、结转记录", "系统：人事管理 › 假期余额", ("yearly", 10, 1)),
    ("BEM_PROCESS", "labor_law", "长病假员工的重返岗位谈话（BEM）", "SGB IX § 167 Abs. 2", "once", "hr", "labor_law", None,
     "定好谁负责、BEM 档案放哪里、谁能看、保存多久。邀请信用文书模板 BEM_EINLADUNG（附数据说明和回执），先请律师看。12 个月内病假合计超过 6 周的员工必须主动邀请；本人可以不接受。系统会提醒人事，记录单独保存，不写诊断。",
     "流程说明、邀请信模板；每次邀请和结果", "劳动法律师；Inklusionsamt", ("date", 2027, 2, 28)),
    ("SEVERE_DISABILITY", "labor_law", "重度残疾员工比例申报和补偿金", "SGB IX §§ 154, 160, 163", "yearly", "hr", "labor_law",
     "年平均 20 个以上岗位", "3 月 31 日前向劳动局在线申报上一年的数据（IW-Elan）；不到 5 % 的同时交补偿金。招聘前先问劳动局有没有合适的重度残疾求职者。",
     "申报回执、付款凭证", "IW-Elan：https://www.iw-elan.de", ("yearly", 3, 31)),
    ("MATERNITY", "labor_law", "怀孕员工：马上报主管机关并评估岗位", "MuSchG §§ 4, 5, 10, 27", "event", "hr", "labor_law", None,
     "知道后马上向州主管机关报告（北威州有在线表格），重新评估岗位：晚上 8 点到早上 6 点不上班、每天最多 8.5 小时、不搬重物。不能告诉无关的人。步骤见「应急流程 › 员工怀孕」。",
     "报告回执、岗位评估（保存 2 年）", "企业医生；北威州：https://www.arbeitsschutz.nrw.de", None),
    ("MASS_DISMISSAL", "labor_law", "集中解约先向劳动局申报", "KSchG § 17", "event", "hr", "labor_law",
     "30 天内解约人数到线：21–59 人的企业 6 人起，60–499 人 10 % 或 26 人起，500 人以上 30 人起", "公司提出的协商解除也算。发解约信之前申报，有员工委员会的先协商；"
     "漏了全部解约无效，事后补不了。项目结束要一起减人时先问律师。系统到线会提醒。", "申报回执、协商记录", "劳动法律师；联邦劳动局", None),
    ("LAW_WATCH", "labor_law", "每季度核对法律变化", "见「怎么做」", "quarterly", "admin", "labor_law", None,
     "和律师、税务师核对这几项（2026-12-27 的状态）：① 最低工资 2027-01-01 起 14.60 €，派遣最低工资 2027-04-01 起 15.87 €；"
     "② 派遣法新规定 2027-01-01 起生效（BGBl. 2026 I Nr. 411），说明书和派遣通知按新文本；③ 工资资料电子化豁免延到 2027 年底是否已公布；④ 薪酬透明法：欧盟期限已过，德国还没有草案；"
     "⑤ 工时法改为按周计算：还没有草案，仍按每天 8 / 10 小时；⑥ 安全员新规定的工伤保险细则（约 2027-04-01）。",
     "核对记录（日期、谁、结论）", "https://www.bmas.de；https://www.recht.bund.de", ("date", 2027, 1, 31)),
    ("NOTICES_POSTED", "labor_law", "必须张贴或公开的法律文本", "ArbZG § 16；AGG § 12；MuSchG § 26 等", "yearly", "hr", "labor_law", None,
     "在每个仓库公告栏或员工 App 公开：工作时间法、平等待遇法、母婴保护法等现行文本；每年检查是否有新版本。",
     "公告照片或 App 截图", "法律原文：https://www.gesetze-im-internet.de", None),
    ("AGG_OFFICE", "labor_law", "反歧视投诉受理人", "AGG § 13", "once", "hr", "labor_law", None,
     "指定一名受理人并告知员工。", "任命和告知记录", "劳动法律师", None),
    # ── 外国人 ────────────────────────────────────────────────────────────────
    ("WORK_PERMIT_CHECK", "immigration_law", "外籍员工居留和工作许可核查与到期跟踪", "AufenthG § 4a", "event", "hr", "immigration_law",
     "雇用非欧盟员工", "入职前核查原件并复印存档；到期前 3 个月提醒员工延期；不允许工作的不得上岗。",
     "许可复印件（带核查日期和核查人）", "外国人法律师；当地外国人管理局", None),
    ("AUEG_FOREIGNERS", "immigration_law", "非欧盟员工能否做派遣", "BeschV § 40", "event", "hr", "immigration_law",
     "派遣非欧盟员工", "需要劳动局批准才能工作的非欧盟员工，一般不能作为派遣员工；派工前确认许可类型。",
     "律师书面确认（按许可类型）", "外国人法律师", None),
    ("FOREIGNER_REPORTS", "immigration_law", "外籍员工：离职报告和入职告知", "AufenthG §§ 4a Abs. 5, 45c, 60c Abs. 5, 60d Abs. 3", "event", "hr", "immigration_law",
     "雇用非欧盟员工", "为工作发的许可，工作提前结束要在 4 周内报外国人管理局；持容忍居留（Duldung）的 2 周。签合同时人还在国外的，最晚第一天用文字告知可以免费咨询劳动法（Faire Integration）。"
     "系统会提醒人事。", "报告回执、告知书", "当地外国人管理局；https://www.faire-integration.de", None),
    # ── 劳动安全 / 企业医生 ───────────────────────────────────────────────────
    ("SAFETY_SPECIALIST", "safety", "委托安全专员", "ASiG § 5；DGUV Vorschrift 2", "once", "admin", "safety", None,
     "签外部服务合同，确认每年服务时数（工伤保险机构规定）。", "服务合同、年度服务报告", "工伤保险机构；VDSI", None),
    ("COMPANY_DOCTOR", "occupational_medicine", "委托企业医生", "ASiG § 2；DGUV Vorschrift 2", "once", "admin", "occupational_medicine", None,
     "签外部服务合同（可以和安全专员同一家）。", "服务合同、年度服务报告", "VDBW；工伤保险机构", None),
    ("RISK_ASSESSMENT", "safety", "每个仓库的风险评估", "ArbSchG §§ 5, 6", "yearly", "ops", "safety", None,
     "安全专员和现场负责人一起做；新仓库、新流程（叉车、卸柜）时更新；派遣时也要评估客户工位。",
     "每个仓库的风险评估文件", "安全专员；工伤保险机构的行业模板", None),
    ("SAFETY_BRIEFING", "safety", "年度安全培训", "ArbSchG § 12；DGUV Vorschrift 1 § 4", "yearly", "ops", "safety", None,
     "入职时和每年至少一次，用员工能听懂的语言；派遣员工到新客户时再做现场培训。", "签到表或系统培训记录",
     "安全专员；系统：人事管理 › 培训记录", None),
    ("SAFETY_OFFICERS", "accident_insurance", "指定安全员（员工兼任）", "SGB VII § 22；DGUV Vorschrift 1 § 20", "once", "ops", "accident_insurance",
     "员工 50 人以上；21–49 人只有风险评估认为有特别危险时才要（2026-05-29 起的新规定）", "人数和分布按风险评估定；没有特别危险、不到 250 人的，指定一人就够。报名工伤保险机构的培训。", "任命书、培训证明", "工伤保险机构", None),
    ("FIRST_AIDERS", "accident_insurance", "急救员（仓库一般为在场人数的 10 %），每 2 年复训", "DGUV Vorschrift 1 § 26", "biennial", "ops", "accident_insurance", None,
     "按每班在场人数配置，培训费一般由工伤保险机构承担。", "培训证明（带有效期）", "工伤保险机构", None),
    ("FIRE_WARDENS", "safety", "消防助理员（一般约 5 %）", "ArbSchG § 10；ASR A2.2", "once", "ops", "safety", None,
     "由安全专员按现场确定人数并安排培训；定期复训。", "培训证明", "安全专员", None),
    ("SAFETY_COMMITTEE", "safety", "劳动安全委员会会议（每季度）", "ASiG § 11", "quarterly", "admin", "safety", "员工 20 人以上",
     "老板（或授权人）、企业医生、安全专员、安全员参加，有员工委员会的加上员工委员会。", "会议纪要", "安全专员", None),
    ("MEDICAL_CHECKS", "occupational_medicine", "职业体检（夜班、重体力搬运等）", "ArbMedVV；ArbZG § 6 Abs. 3", "yearly", "hr", "occupational_medicine", None,
     "企业医生确定哪些岗位要做或要提供体检；派遣员工的体检由我们负责（除非合同另有约定）。一年 48 天以上夜班的员工，系统会列出名单提醒人事（智能体 › 夜班体检）。", "体检提供和参加记录（不含诊断）",
     "企业医生", None),
    ("CONTAINER_GAS", "safety", "熏蒸集装箱开柜前检测和通风流程", "GefStoffV；TRGS 512", "yearly", "ops", "safety", "卸进口集装箱",
     "安全专员制定开柜前检测、通风流程和培训；WMS 卸柜步骤里拍照留证。", "流程文件、培训记录、检测记录", "安全专员；工伤保险机构", None),
    ("FORKLIFT_PERMITS", "safety", "叉车驾驶授权和培训", "DGUV Vorschrift 68；DGUV Grundsatz 308-001", "yearly", "ops", "safety", "使用叉车",
     "有培训证明的人才能书面授权驾驶；每年至少一次培训。", "驾驶授权书、培训证明", "安全专员", None),
    # ── 数据保护 ──────────────────────────────────────────────────────────────
    ("DPO_APPOINT", "data_protection", "指定数据保护官", "DSGVO Art. 37；BDSG § 38", "once", "admin", "data_protection",
     "经常处理个人数据的人员达 20 人以上时法定必须；没达到也建议请", "签合同，向州数据保护机构报告联系方式。", "合同、报告回执",
     "GDD；BvD；北威州数据保护机构：https://www.ldi.nrw.de", None),
    ("DATA_RECORDS", "data_protection", "处理活动清单", "DSGVO Art. 30", "yearly", "admin", "data_protection", None,
     "列出所有处理：人事、打卡定位、证件、WMS 客户数据、WhatsApp 沟通等；每年更新。", "处理活动清单", "数据保护官", None),
    ("DATA_PROCESSING_AGREEMENTS", "data_protection", "数据处理协议（客户 WMS、云服务、工资外包）", "DSGVO Art. 28", "event", "admin", "data_protection", None,
     "每个替我们处理数据的服务商、我们替客户处理数据的客户，都要签数据处理协议。", "已签协议", "数据保护官", None),
    ("EMPLOYEE_PRIVACY_NOTICE", "data_protection", "员工数据保护告知书", "DSGVO Art. 13", "once", "hr", "data_protection", None,
     "入职时交给员工（含打卡定位、照片、App 的说明），员工能看懂的语言。", "告知书和签收", "数据保护官", None),
    ("DATA_BREACH", "data_protection", "数据泄露 72 小时内报告", "DSGVO Art. 33, 34", "event", "admin", "data_protection", None,
     "手机丢失、发错工资条、账号被盗都算。发现后马上告诉数据保护官；有风险的 72 小时内报州数据保护机构，风险高的还要告诉本人。不用报的也要记下原因。步骤见「应急流程 › 数据泄露」。",
     "事件记录、报告回执", "数据保护官；北威州数据保护机构：https://www.ldi.nrw.de", None),
    ("DATA_DELETION", "data_protection", "删除计划：到期的人事数据要删", "DSGVO Art. 5 Abs. 1 e, Art. 17", "yearly", "admin", "data_protection", None,
     "和数据保护官、税务师定好每类数据保存多久，例如：应聘资料被拒后约 6 个月，工时记录至少 2 年，工资账户 6 年，记账凭证 8 年；每年检查一次。删除前先确认没有诉讼和稽查。",
     "删除计划、每年的执行记录", "数据保护官；税务师", ("date", 2027, 3, 31)),
    ("AI_USE", "data_protection", "使用人工智能（AI）的规定", "KI-VO（EU 2024/1689）Art. 4, 26, 50, Anhang III", "yearly", "admin", "data_protection",
     "系统里开了 AI 功能", "现在：帮助使用的人了解 AI 能做什么、不能做什么；让人知道自己在和 AI 对话。从 2027-12-02 起：用 AI 筛选应聘者、排班分配或考核属于高风险，"
     "要有人监督并提前告诉员工。现在系统里的 AI 不替人做这些决定，要改之前先问数据保护官。", "培训记录、使用清单", "数据保护官；https://www.bundesnetzagentur.de", ("date", 2027, 3, 31)),
    # ── 保险 ──────────────────────────────────────────────────────────────────
    ("BG_PAYROLL_REPORT", "accident_insurance", "向工伤保险机构报送年度工资总额", "SGB VII § 165", "yearly", "fin", "tax", None,
     "每年 2 月 16 日前报送上一年数据（税务师通常代办）。", "报送回执", "工伤保险机构；税务师", ("yearly", 2, 16)),
    ("INSURANCE_LIABILITY", "insurance", "营业责任险（含派遣和在客户场地的损坏）", "合同和风险需要", "yearly", "admin", "insurance", None,
     "保险经纪每年审一次保额和范围；客户合同要求的保额要满足。", "保单、年度审查记录", "保险经纪；系统：行政工作台 › 资产（保险）", None),
    ("INSURANCE_GOODS", "insurance", "仓储货物 / 客户货物责任险", "HGB §§ 467 ff.；客户合同", "yearly", "admin", "insurance", "在仓库里处理客户货物",
     "按客户合同的赔偿责任投保；理赔流程写清楚。", "保单", "保险经纪", None),
    ("INSURANCE_VEHICLES", "insurance", "车辆和叉车保险", "PflVG（车辆）", "yearly", "admin", "insurance", "有车辆或叉车", "每年审查。", "保单",
     "保险经纪；系统：行政工作台 › 资产", None),
    # ── 协会 / 公司 ───────────────────────────────────────────────────────────
    ("GVP_MEMBERSHIP", "association", "GVP 会员（如加入）：会费和分支机构数量申报", "GVP 会费规定", "yearly", "admin", "association", "已加入 GVP",
     "每年 1 月 31 日前缴会费，按时申报分支机构数量（晚报按上一年会费的两倍收）。", "缴费凭证、申报回执", "https://personaldienstleister.de", ("yearly", 1, 31)),
    # ── 集团 ──────────────────────────────────────────────────────────────────
    ("GROUP_AUE_FRAME", "labor_law", "集团内派遣框架协议（出借方有派遣许可）", "AÜG § 1、§ 12；§ 1 Abs. 3 Nr. 2 AÜG", "yearly", "admin", "labor_law",
     "员工被派到另一家集团公司的工作包上", "出借方必须有派遣许可（建议统一由 Rental 579 出借）；签书面框架协议（模板 KONZERN_AUE），每次派遣前写明员工姓名；"
     "每年复核。集团内例外只适用于「不是为了出借而雇用」的员工，不要依赖它。", "框架协议、每次派遣的员工名单", "系统：集团 › 模板 / 内部结算；劳动法律师", None),
    ("GROUP_SETTLEMENT", "tax", "集团内部月度结算（派遣工时、共享服务费）开票入账", "AO § 90（独立交易原则）；UStG § 1、§ 2 Abs. 2 Nr. 2", "monthly", "fin", "tax", "集团公司之间有人员或服务往来",
     "每月在「集团 › 内部结算」生成结算单并开具发票（成本加成）；各公司独立纳税时含增值税，成立增值税税务集团后为不征税内部交易。",
     "内部发票、结算明细", "系统：集团 › 内部结算；税务师", ("monthly", 15)),
    ("GROUP_TP_REVIEW", "tax", "集团内定价（加成率、共享服务费）年度复核和书面依据", "AO § 90 Abs. 3；§ 1 AStG 类推（国内集团：隐性利润分配风险）", "yearly", "fin", "tax", None,
     "税务师每年确认加成率和月费有成本依据，写一页说明存档；关联公司之间不按市场价结算，税务局可以按隐性利润分配处理。",
     "定价说明、成本计算", "税务师", None),
    ("GROUP_ORGANSCHAFT", "tax", "税务集团（Organschaft）方案评估", "KStG §§ 14 ff.；UStG § 2 Abs. 2 Nr. 2；GewStG § 2 Abs. 2", "once", "fin", "tax", None,
     "请税务师评估：控股 + 利润转移协议（至少 5 年）可以盈亏互抵；增值税税务集团让内部结算不征税。前提是财务、经济、组织上的一体化。",
     "税务师意见书", "税务师", None),
    ("GROUP_PERMITS_INSURANCE", "insurance", "每家公司各自的许可、保险、工伤保险登记", "AÜG § 1；SGB VII § 136", "yearly", "admin", "insurance", None,
     "每家 GmbH 单独：派遣许可（只有派遣公司）、营业责任险、工伤保险机构登记和风险等级；不能共用一张保单除非保单明确列出所有公司。",
     "各公司的许可和保单", "系统：集团 › 公司；保险经纪", None),
    ("GROUP_BRAND", "legal", "集团品牌与法律主体检查：合同、发票、网站只用 GmbH 全名", "§ 35a GmbHG（商业信函必备信息）；§ 5 DDG（Impressum）；§ 5 UWG（不得误导）", "yearly", "admin", "labor_law", None,
     "「集团」只是品牌：抬头、合同、发票、Impressum 必须写具体 GmbH 的全名、地址、登记法院和号码、总经理；可以加一行「Ein Unternehmen der … Gruppe」。"
     "每年检查一次网站、模板和名片；三家公司各自的股东会每年开一次并留决议。", "检查记录、Impressum 截图、股东会决议", "系统：集团 › 公司；公司法律师", None),
    ("TRANSPARENCY_REGISTER", "tax", "透明登记（最终受益人）", "GwG §§ 19, 20", "event", "admin", "tax", None,
     "股东或最终受益人变化时更新登记。", "登记确认", "透明登记平台：https://www.transparenzregister.de", None),
]

# Default texts the law has overtaken: seed() replaces a text only where the row still carries the old default word for word
# (what 行政 has written themselves stays).
SUPERSEDED = {
    ("AUEG_PERMIT", "how_to"): [
        "到期前 3 个月向劳动局申请延期；地址、负责人变化要报告。",
    ],
    ("AUEG_NOTIFY_CHANGES", "how_to"): [
        "开设、迁移、关闭做派遣的分支机构要**事先**报告；管理层变更要事后报告；劳动局要求时提供资料。（旧的「每半年报统计」规定已于 2017 年取消。）",
    ],
    ("SAFETY_OFFICERS", "applies_if"): [
        "员工 20 人以上",
    ],
    ("SAFETY_OFFICERS", "how_to"): [
        "每个仓库或班组指定一人，报名工伤保险机构的培训。",
    ],
    ("MEDICAL_CHECKS", "how_to"): [
        "企业医生确定哪些岗位要做或要提供体检；派遣员工的体检由我们负责（除非合同另有约定）。",
    ],
}
