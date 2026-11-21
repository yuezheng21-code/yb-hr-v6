"""企业研究 / 知识库 /api/v1/knowledge — the operating manuals, research papers and template guides in one
place, grouped by topic, each linked to the system pages and document templates it talks about.

The documents are the Markdown files under docs/ (shipped in the image). Only the files in the catalogue are
served, by key, so nothing else on disk can be read. 目的只有一个：提效、降本、合规、减错。"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.services.markdown_lite import render

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])
DOCS_DIR = Path(__file__).resolve().parents[2] / "docs"
# The company's own people only. Until 2026-11-20 the role sup was in this list, so an outside labour supplier's login
# could read all of it: group structure, tax and financing, how audits and risk events are handled (found by the
# patrol). A supplier, a customer and a worker account have no business here.
READ_ROLES = {"admin", "hr", "fin", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "team_leader", "ceo", "chair"}

CATEGORIES = [
    ("labor", "用工模式与合同", "零星用工三种模式、派遣与承揽、合同模板、入职试工"),
    ("payroll", "工资与财务操作", "工资月、Zeitkonto、§ 3b 免税补贴、现金账、账单与 DATEV"),
    ("tax", "财税与资金", "报税缴税、延期、保理与信用保险、稽查应对"),
    ("legal", "法务与合规", "外部顾问、必须项、风险事件、工时证据效力"),
    ("safety", "安全与健康", "安全员、企业医生、岗前培训、事故处理"),
    ("training", "学徒与降本", "双元制 Ausbildung、合法降本工具"),
    ("group", "集团结构", "三家公司、无主体集团、内部结算、定价"),
    ("ops", "现场与运营", "工时、三方核验、组织链条、运营口径、WMS 对接"),
    ("system", "系统说明", "流程图与助手、图形规范、权限、接口"),
]

# key, title, category, summary, file, related pages [(label, path)], related templates [codes]
CATALOG = [
    ("casual_three", "零星用工三种模式（短期 / Minijob / 随叫随到）", "labor", "临时邀约怎么用人才合法又省钱：三种模式的条件、成本、风险、系统操作和合同模板一览。",
     "零星用工三种模式.md", [("临时用工 70 天", "/short-term"), ("人事档案", "/employees"), ("文书模板", "/templates")],
     ["RAHMEN_KURZFRISTIG", "EINSATZ_KURZFRISTIG", "ERKLAERUNG_KURZFRISTIG", "AV_MINIJOB", "ERKLAERUNG_MINIJOB", "AV_ABRUF"]),
    ("contracts_gvp", "工人合同与 GVP 说明", "labor", "GVP 集体合同的好处和限制、按工时付钱的框架合同、全部工人合同模板、政策变更联动。",
     "工人合同与GVP说明.md", [("政策变更", "/wage-policy"), ("文书模板", "/templates")], ["AV_AUEG", "AV_FESTGEHALT_ZEITKONTO", "AV_ABRUF", "RAHMEN_KURZFRISTIG", "AV_MINIJOB", "ZUSATZ_ZEITKONTO", "AENDERUNG_MINDESTLOHN"]),
    ("temp_gvp_ops", "临时用工与 GVP 操作说明（人事 / 财务）", "labor", "三类人三套规则：派遣员工、临时工 70 天、工资底线上调时谁做什么。",
     "临时用工与GVP操作说明.md", [("临时用工 70 天", "/short-term"), ("政策变更", "/wage-policy"), ("客户合同与工作包", "/delivery-setup")], ["EINSATZ_KURZFRISTIG", "ERKLAERUNG_KURZFRISTIG"]),
    ("onboarding", "德国员工入职与试工流程", "labor", "岗位了解日 vs 有薪试工、安全用品发放、岗前培训门禁、AÜG 与供应商人员责任。",
     "德国员工入职与试工流程.md", [("招聘", "/recruit"), ("人事档案", "/employees"), ("SOP 库", "/sop")], ["SCHNUPPERTAG", "AV_PROBEARBEIT", "AV_BEFRISTET", "UNTERWEISUNG_NACHWEIS"]),
    ("personnel_file", "人事档案模块说明", "labor", "档案、合同、审批、文书生成、离职链条。", "人事档案模块.md", [("人事档案", "/employees")], []),
    ("finance_ops", "财务操作说明（工资月 / Zeitkonto / § 3b / 现金账）", "payroll", "每月日历、薪资方式、工资流程、Zeitkonto、免税补贴、现金账、常见问题。",
     "财务操作说明.md", [("工资月", "/finance?tab=payroll"), ("免税补贴 §3b", "/finance?tab=sfn"), ("现金账", "/cash-book")], ["MITTEILUNG_LOHNVERZUG"]),
    ("finance_center", "财务中心：工资条、账单、DATEV", "payroll", "工资条、甲方账单（XRechnung）、DATEV 导出的口径和操作。",
     "财务中心_工资条_账单_DATEV.md", [("财务中心", "/finance"), ("DATEV / 税务", "/finance?tab=datev")], ["KUNDE_MAHNUNG"]),
    ("vouchers", "财务票据与公司信息查找", "payroll", "凭证类型、§ 14 UStG 必备信息、公司信息去哪查。", "财务票据与公司信息查找V1.md", [("费用与票据", "/finance?tab=documents")], []),
    ("factoring", "应收账款保理与信用保险指导", "tax", "保理形式、规模测算、怎么选保理公司和信用保险、建议路线。",
     "应收账款保理与信用保险指导.md", [("甲方账单", "/finance?tab=invoices"), ("外部顾问与合规", "/compliance-hub")], ["KUNDE_ABTRETUNGSANZEIGE", "KUNDE_MAHNUNG"]),
    ("risk_events", "风险事件处理手册（稽查 / 事故 / 罢工 / 工资晚发 / 加量 / 理赔 / 回款拖延）", "legal", "每种事件：原则、步骤、谁做、找谁、不要做、要留存。",
     "风险事件处理手册.md", [("应急流程", "/compliance-hub"), ("部门流转", "/admin-flows")], ["FINANZAMT_STUNDUNG", "KUNDE_STOERUNGSANZEIGE", "MITTEILUNG_LOHNVERZUG", "KUNDE_ZUSATZAUFTRAG"]),
    ("advisors", "外部顾问与合规指导（财税 / 法务 / 安全员 / 企业医生 / 保险 / 协会）", "legal", "必须项清单、第一次上线 5 步、怎么找怎么筛选服务商、文件去哪找。",
     "外部顾问与合规指导.md", [("外部顾问与合规", "/compliance-hub")], ["UNTERWEISUNG_NACHWEIS", "VORSORGE_ANGEBOT"]),
    ("time_evidence", "工时记录合规与证据效力", "legal", "现行义务、什么记录在法庭上有分量、系统手段、还需公司完成的事。",
     "工时记录合规与证据效力.md", [("工时记录", "/timesheets"), ("三方核验", "/verifications")], []),
    ("verification", "三方核验流程", "ops", "工人、仓库、客户各确认什么，状态和边界。", "三方核验流程.md", [("三方核验", "/verifications")], []),
    ("org_chain", "组织任命与现场链条", "ops", "链条、任命、范围、谁能在哪里干活、合同不混用。", "组织任命与现场链条.md", [("组织架构图", "/org-chart"), ("驻场编制", "/staffing")], []),
    ("ops_closure", "运营模块闭环与数据口径", "ops", "一条事实多个结果、三类数量四类金额、甲方晚确认工时、工资期与报税日历。",
     "运营模块闭环与数据口径.md", [("作业记录", "/operations"), ("结算", "/settlements")], []),
    ("safety_health", "安全员与企业医生（节选自外部顾问与合规指导）", "safety", "要不要自己设安全员和企业医生、DGUV V2 时间、岗前培训、事故流程——见指导第 3 节「劳动安全 / 企业医生」和手册第 5 节。",
     "外部顾问与合规指导.md", [("外部顾问与合规", "/compliance-hub"), ("SOP 库", "/sop")], ["UNTERWEISUNG_NACHWEIS", "VORSORGE_ANGEBOT"]),
    ("ausbildung", "Ausbildung 与合法降本研究", "training", "招学徒的资质、薪酬标准、规矩、同样合法见效更快的降本工具、建议路线。",
     "Ausbildung与合法降本研究.md", [("学徒 / Ausbildung", "/ausbildung"), ("集团 › 合同模板", "/group?tab=templates")],
     ["AV_AUSBILDUNG", "KONZERN_VERBUNDAUSBILDUNG"]),
    ("customer_sla_co", "甲方合同附件：SLA、变更单（CO）与配套模板", "labor", "一份客户合同该有的附件：SLA 指标和减价封顶、变更单流程、作业 / 验收记录、价格调整条款与调价通知、其他必备条款（保底量、等待时间、§ 13 MiLoG、挖人费）。",
     "甲方合同附件_SLA与变更单.md", [("客户合同与工作包", "/delivery-setup"), ("SLA 月报", "/sla-reports"), ("集团 › 合同模板", "/group?tab=templates"), ("政策变更", "/wage-policy")],
     ["KUNDE_SLA_ANLAGE", "KUNDE_CHANGE_ORDER", "KUNDE_LEISTUNGSNACHWEIS", "KUNDE_PREISANPASSUNG", "KUNDE_ZUSATZAUFTRAG", "KUNDE_WERKVERTRAG"]),
    ("tickets_mail", "工单（IT 改进）与邮件 / 信函：怎么想、怎么做", "system", "要不要工单系统（要，一个入口，就地提、IT 接单、提出人验收、看板投票、导出给开发）；邮件分三步先把发做扎实；挂号信什么时候必须、亲笔签名原件、怎么接 Post。",
     "工单与邮件信函设计.md", [("工单 / 改进建议", "/tickets"), ("邮件与信函", "/mail")], ["KUNDE_MAHNUNG", "KUENDIGUNG_ORDENTLICH", "ABMAHNUNG"]),
    ("ui_translation", "界面翻译与 AI 供应商说明", "system", "中英德阿界面翻译怎么运作（词典 + 实时替换 + AI 批量翻译 + 人工核对）、Gemini 免费额度和 Claude 怎么配置、助手的翻译技能、一个登录入口。",
     "界面翻译与AI供应商说明.md", [("界面翻译", "/ui-translations")], []),
    ("wms_pairing", "WMS 对接 HR 说明：一个对接码", "system", "客户仓 WMS 怎么一键连上本系统：HR 生成对接码（地址 + 仓库 + 推送密钥 + 单点登录密钥），WMS 管理员粘贴一次点「连接」；重新生成即换钥；旧部署的环境变量仍是兜底；安全要点和排错。",
     "WMS对接HR说明.md", [("客户仓 WMS", "/wms-links")], []),
    ("group_structure", "集团结构优化方案（三家公司）", "group", "边界、钱怎么流、承揽的生命线、税务设计、风险隔离、学徒放哪家、上线步骤。",
     "集团结构优化方案.md", [("集团", "/group"), ("内部结算", "/group?tab=intercompany")], ["KUNDE_AUE_RAHMEN", "KUNDE_WERKVERTRAG", "KUNDE_DIENSTVERTRAG_SERVICE", "KONZERN_AUE", "KONZERN_DIENSTLEISTUNG", "KONZERN_FAHRZEUGMIETE", "KONZERN_RICHTLINIE"]),
    ("group_no_entity", "集团没有法律主体：怎么处理", "group", "三家独立 GmbH、集团只是品牌：现在怎么做才稳，什么时候值得设控股，税务集团的前提。",
     "集团无主体的处理方案.md", [("集团 › 公司", "/group"), ("外部顾问与合规", "/compliance-hub")], ["KONZERN_RICHTLINIE", "KONZERN_DIENSTLEISTUNG"]),
    ("flows_assistant", "流程图与智能助手说明", "system", "每个流程页的流程块怎么读、每个流程的步骤、问助手两种模式、发出去什么。", "流程图与智能助手说明.md", [], []),
    ("visual_guide", "图形与导航规范（VISUAL_GUIDE）", "system", "哪种问题用哪种图、返回和跳转规则、扫码、现场平板、App。", "VISUAL_GUIDE.md", [], []),
    ("list_tools", "列表筛选与导出", "system", "所有列表共用的筛选、合计、导出。", "列表筛选与导出.md", [], []),
    ("mobile", "工人手机端与仓库终端说明", "ops", "工人手机 4 个页签、现场平板。", "工人手机端与仓库终端说明.md", [("现场派工", "/site-dispatch")], []),
    ("admin_flows", "行政流转与数据备份试运行", "system", "跨部门流转事项、备份。", "行政流转与数据备份试运行.md", [("部门流转", "/admin-flows")], []),
    ("external_api", "对外接口（YBKPI 与卸柜软件）", "system", "外部系统推送作业数据的接口。", "对外接口_YBKPI与卸柜软件.md", [("集成管理", "/integrations")], []),
    ("event_channels", "事件通道梳理与待办中心：出了事归谁、在哪看", "system", "系统里五条「出了事」的通道（问题监控、WMS 异常、部门流转、合规必须项、工单）各管什么、重叠在哪；决定：不合并表，加一个人人都有的「待办中心」、通道之间加「转工单」链接、统一通知措辞和负责人显示；什么不做，下一步。",
     "事件通道梳理与待办中心.md", [("待办中心", "/inbox"), ("问题监控", "/issue-monitor"), ("部门流转", "/admin-flows"), ("工单 / 改进建议", "/tickets"), ("外部顾问与合规", "/compliance-hub")], []),
    ("wms_work_hub", "WMS 作业中枢与仓库方系统对接方案", "ops", "仓库方 WMS / ERP 按工作包推工作、我们派人执行、结果写回：两种角色（库存主账 vs 作业中枢）、连接器到标准工单到派工到执行到回传和对账、主系统与 WMS 分工表、先接哪些系统、已有和缺的、P0–P3 路线、数据保护与接口合同要点。",
     "WMS作业中枢与仓库方系统对接方案.md", [("仓库作业", "/warehouse-ops"), ("客户合同与工作包", "/delivery-setup"), ("SLA 月报", "/sla-reports"), ("现场派工", "/site-dispatch"), ("客户仓 WMS（高级设置）", "/wms-links"), ("企业研究 / 知识库", "/research")],
     ["KUNDE_WERKVERTRAG", "KUNDE_DIENSTVERTRAG_SERVICE", "KUNDE_SLA_ANLAGE", "KUNDE_CHANGE_ORDER"]),
    ("wms_warehouse_link", "HR 与 WMS 仓库打通方案", "ops", "WMS 直接挂在 HR 下：每个甲方的仓就是 HR 里的一个仓库，人和任务按仓对上。层级是甲方 → 片区 → 仓库 → WMS 模式 → WMS 仓；甲方的仓只认「① 甲方 × 仓库」的关联，片区就是仓库的片区，不另建分组；老板已定的默认决定（可随时改）；阶段 1（仓库的 WMS 模式和仓库页、甲方 ∩ 片区任命、WMS 权限跟着仓库走、计件记录丢失修复、平台开通接口、一键开通 / 同步 WMS）和阶段 2（人员名单、驻场结束停号、工人「仓库扫码作业」、派工到 PDA、HR 作业变 WMS 任务、仓库作业菜单）的代码已做完，各有状态表；人员名单同步默认关，处理活动记录和员工告知做完才打开；阶段 3（合同价、旧价建议单迁移、账单改读甲方-仓库关联）；验收线。",
     "HR与WMS仓库打通方案.md", [("仓库作业", "/warehouse-ops"), ("仓库", "/warehouses"), ("客户合同与工作包", "/delivery-setup"), ("驻场编制", "/staffing"), ("关系网", "/relation-network"), ("系统设置 › 人员名单同步", "/settings#wms-roster-sync"), ("客户仓 WMS（高级设置）", "/wms-links")], []),
    ("wms_roster_vvt", "人员名单下发：处理活动记录与员工告知（草稿）", "legal", "HR 下发给客户仓 WMS 的人员名单（工号、短名、HR 账号号、工人 / 组长）是一条新的员工数据流，开关默认关。打开前要做的两件事：处理活动记录条目草稿（Art. 30 DSGVO：目的、人和数据、接收方、删除期限、技术措施；法律依据待数据保护顾问确认），和中文 + 德文的员工告知（Art. 13 DSGVO）；打开前的清单和还没解决的事。草稿，需数据保护顾问确认。",
     "人员名单下发_处理活动记录与员工告知.md", [("系统设置 › 人员名单同步", "/settings#wms-roster-sync"), ("仓库作业", "/warehouse-ops"), ("外部顾问与合规", "/compliance-hub")], []),
    ("reverse_repair", "逆向处理与售后维修专项方案", "ops", "海外仓 / 跨境电商退货和售后维修专项：值不值得做、靠什么赚钱、哪里会出事；服务目录和决策点；等级、证据、SOP 标准；费用模板（金额待公司填）；技能等级 L0–L3、门禁、培训和 Ausbildung、合法工资结构、KPI 与员工数据保护；HwO / VDE / 电池 / GPSR / ElektroG / DSGVO 清单；由 CDW 来做；要建的模块。",
     "逆向处理与售后维修专项方案.md", [("仓库作业", "/warehouse-ops"), ("客户合同与工作包", "/delivery-setup"), ("SLA 月报", "/sla-reports"), ("现场派工", "/site-dispatch"), ("企业研究 / 知识库", "/research")],
     ["KUNDE_DIENSTVERTRAG_SERVICE", "KUNDE_WERKVERTRAG", "KUNDE_SLA_ANLAGE", "KUNDE_LEISTUNGSNACHWEIS", "KUNDE_CHANGE_ORDER"]),
    ("reverse_defaults", "逆向处理默认标准：等级、证据、SOP、费用（只换模块）", "ops", "老板 2026-11 的四个决定和对系统的意思；默认等级 A–D、使用状态定渠道、等级 × 使用状态决策表；默认决策点；每一步必拍什么；R01–R14 和锂电池 SOP（系统里是未发布的模板，质量负责人审核后发布）；费用代码、标准分钟、成本公式、建议最低价和市场对照；还要有人去办的事（HWK / IHK 定性、VEFK、AVV、保险）。",
     "逆向处理默认标准.md", [("SOP 库", "/sop"), ("技能与资质", "/skills"), ("费用标准与毛利测算", "/cost-model"), ("客户合同与工作包", "/delivery-setup"), ("仓库作业", "/warehouse-ops")],
     ["KUNDE_WERKVERTRAG", "KUNDE_DIENSTVERTRAG_SERVICE", "KUNDE_SLA_ANLAGE"]),
]
_BY_KEY = {c[0]: c for c in CATALOG}


def _entry(c) -> dict:
    key, title, cat, summary, file, pages, templates = c
    return {"key": key, "title": title, "category": cat, "summary": summary, "file": file,
            "pages": [{"label": l, "path": p} for l, p in pages], "templates": templates, "available": (DOCS_DIR / file).exists()}


def _read(user: User) -> None:
    if user.role not in READ_ROLES:
        raise HTTPException(403, "无权访问知识库")


@router.get("")
def catalogue(q: Optional[str] = None, user: User = Depends(get_current_user)):
    _read(user)
    docs = [_entry(c) for c in CATALOG]
    if q:
        needle = q.strip().lower()
        hits = []
        for d in docs:
            text = (d["title"] + d["summary"]).lower()
            if needle in text:
                hits.append(d)
                continue
            path = DOCS_DIR / d["file"]
            if path.exists() and needle in path.read_text(encoding="utf-8", errors="ignore").lower():
                hits.append(d)
        docs = hits
    return {"categories": [{"key": k, "label": l, "sub": s} for k, l, s in CATEGORIES], "docs": docs}


@router.get("/{key}")
def document(key: str, user: User = Depends(get_current_user)):
    _read(user)
    c = _BY_KEY.get(key)
    if c is None:
        raise HTTPException(404, "没有这篇文档")
    path = DOCS_DIR / c[4]
    if not path.exists():
        raise HTTPException(404, f"文件 {c[4]} 不在服务器上")
    html, toc = render(path.read_text(encoding="utf-8"))
    return {**_entry(c), "html": html, "toc": toc, "chars": path.stat().st_size}
