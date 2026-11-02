"""逆向处理 SOP 模板（R01–R14 + 锂电池）：docs/逆向处理默认标准.md 第五节，docs/逆向处理与售后维修专项方案.md 2.1 / 3.3。

Owner decisions 2026-11: we write the defaults ourselves (customers override per client / work package); repair depth is
MODULE SWAP ONLY — no component-level repair, no soldering, no electronic fault diagnosis (R05b is not offered, so there
is no R05b template); R05a scripted function test / triage is allowed. Which company does a step (Yuan Bo Werkvertrag /
CDW Dienstvertrag) is a default written in the text, configured on the work package — a SOP never depends on it.

The templates go into the HR SOP library as working copies WITHOUT any revision, inactive, created by
sop_revisions.TEMPLATE_AUTHOR. Readers, acknowledgements, bindings, the dispatch gate and the WMS downlink only ever see
published revisions, so workers never see a template and are never gated by it until a QA lead reviews, adjusts and
publishes it (SOP › 编辑草稿 › 保存并发布). The legacy backfill skips templates (sop_revisions.backfill_legacy).

Seeding: once per code. The codes seeded are remembered in system setting MARKER_KEY, so a template whose code a QA lead
renamed is not created again; a document that already has the code is never touched. Steps use the shenyisop-v1
structure of frontend/src/pages/Sop.jsx ({key, title, instruction, check, evidence}; check / evidence items are separated
by「；」, which is how the WMS downlink (contract C2) splits them into lists)."""
from __future__ import annotations

import json
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

MARKER_KEY = "reverse_sop_templates_seeded"
AUDIENCE = ["worker", "team_leader", "sup", "warehouse_manager", "wh"]

# ── rules every template repeats (plain, specific; docs/逆向处理默认标准.md 第五节开头) ──────────────────────────
BATTERY_STOP = ("锂电池停止规则：任何一步发现电池鼓包、破损、漏液、发热、冒烟或有焦味，马上停下：不开机、不充电、不拆、不挤压；"
                "戴防护手套把设备放进防火袋或沙箱，送到电池隔离位，在 WMS 把电池状态记为「损坏」或「鼓包」并拍电池状况照，"
                "交给受过 ADR 1.3 培训的同事按 SOP-RBAT 处理。已经冒烟或起火：先报警、疏散，用现场配的灭火器材，不要搬正在冒烟的电池。")
DATA_RULE = ("数据最少：不打开、不浏览设备里的照片、聊天、文件，只看有没有存储、有没有锁；买家姓名和地址只留在面单照片里，"
             "不抄写、不录进别的系统。HR 只收到作业代码、数量和工号。")
AUEG_RULE = "派遣（AÜ）员工不做这份 SOP 的工作包作业；货主和仓库方不能点名派人，派工只由我方现场负责人做。"
NO_DEDUCTION = "出错不扣工资：抽检发现的问题记质量事件，用来复检、补培训和加严抽检，不罚款、不扣钱。"
TEMPLATE_NOTE = ("状态：系统模板（建议值）。质量负责人按客户要求审核、修改并发布后，员工才看得到；发布前不能确认、不能绑定，"
                 "也不会卡派工。")
YUANBO = "Yuan Bo GmbH，承揽合同（Werkvertrag，按件计价，结果可验收）"
CDW = "CDW Projekt GmbH，服务合同（Dienstvertrag）"
COMPANY_NOTE = "公司和合同模式是默认分工，在「客户合同与工作包」里按客户改；SOP 内容不随公司变。"


def _s(key: str, title: str, how: str, check: str = "", evidence: str = "") -> dict:
    return {"key": key, "title": title, "instruction": how, "check": check, "evidence": evidence}


def _flow(*nodes: tuple) -> list[dict]:
    out = []
    for i, n in enumerate(nodes):
        kind, label = n[0], n[1]
        out.append({"key": f"flow-{i + 1}", "type": kind, "label": label,
                    "yes": n[2] if len(n) > 2 else "", "no": n[3] if len(n) > 3 else ""})
    return out


# code, title, category, description, purpose, company, skills, fee, extra rules, steps, flowchart
TEMPLATES: list[dict] = [
    {"code": "SOP-R01", "title": "R01 退货收货登记", "category": "process",
     "description": "退货包裹到仓：扫单、查外箱、拍外箱照、匹配 RMA、放退货待检区。计费 RET_RECEIPT（每个包裹一次）。",
     "purpose": "每个退货包裹在拆包之前留下到货时间和外箱证据，并和 RMA / 原订单对上。到货时间是卖家退款时限的起点，外箱照是扣价值损失补偿（Wertersatz）的证据。",
     "company": YUANBO, "skills": "技能 RET_RECEIVE（退货收货 / 初检）达到 L2；L1 在训只能在带教人身边做，100 % 复检。安全指导（Unterweisung）有效。",
     "fee": "RET_RECEIPT：每个包裹一次，收货登记完成时。标准工时 1,5 分钟 / 包裹，工资档 L1（建议值）。",
     "extra": "", "steps": [
        _s("r01-1", "准备工位", "打开 PDA「退货收货」，确认登录的是本人工号（和 HR 一致）。看一眼退货待检区、隔离位、电池隔离位有没有空位，防火袋和灭火器材在不在。",
           "PDA 登录的是本人工号；电池隔离位和灭火器材在位"),
        _s("r01-2", "扫运单号或 RMA", "扫面单上的运单号或 RMA 号，扫不出来的手输。系统提示「找不到单 / 没有预报」的，不拆包，按 SOP-R02 无主件处理。",
           "一个包裹只扫一次；找不到单的不拆包", "系统收货时间（自动记录）"),
        _s("r01-3", "查外箱和封口", "看外箱有没有破损、二次封箱、受潮、异味，封口胶带是不是原样。有异常在 PDA 选原因。外箱发热、有焦味的按锂电池停止规则处理。",
           "破损、二次封箱、受潮都要选具体原因，不能只写「其他」；发热或焦味先停"),
        _s("r01-4", "拍外箱照", "在拆包、清洁之前拍：外箱全貌（面单朝上）、封口特写。照片自动带时间。",
           "面单条码清楚；照片在拆包之前拍", "外箱照（含面单）；封口 / 胶带照"),
        _s("r01-5", "匹配和核数", "系统按 RMA / 订单匹配货主。核对预报件数和外箱标注；对不上的在 PDA 记「件数差异」，不要自己补齐或改数。",
           "货主和 RMA 号对；差异有记录"),
        _s("r01-6", "放退货待检区", "按货主放到退货待检区，扫库位确认。货值达到视频门槛（默认 500 €）的放待录像位：开箱时要录像（SOP-R04）。",
           "扫库位确认；不同货主不混放", "库位扫码记录")],
     "flow": _flow(("start", "包裹到仓"), ("decision", "找到 RMA / 运单号？", "查外箱、拍外箱照", "不拆包，转 SOP-R02 无主件"),
                   ("decision", "外箱发热 / 焦味？", "停下，转 SOP-RBAT", "继续"), ("action", "匹配货主、核件数"), ("end", "放退货待检区"))},

    {"code": "SOP-R02", "title": "R02 无主件识别与移交", "category": "process",
     "description": "找不到单的退货：隔离、找线索、货主认领；到期没人认领就移交并签收，绝不销毁。计费 RET_UNKNOWN（货主认领时）。",
     "purpose": "找不到 RMA 或订单的退货不丢、不乱上架，在识别窗口内找到货主；找不到的有据可查地移交。",
     "company": YUANBO, "skills": "技能 RET_RECEIVE 达到 L2。",
     "fee": "RET_UNKNOWN：每件一次，货主认领时。标准工时 6 分钟 / 件，工资档 L1（建议值）。",
     "extra": "识别窗口默认 30 天（建议值，写进 SLA 前和客户确认）。", "steps": [
        _s("r02-1", "隔离", "放无主件隔离位，PDA 建无主件记录（运单号、到货时间、外箱照）。", "不和有主的退货混放", "外箱照（含面单）"),
        _s("r02-2", "找线索", "拆外包装找线索：装箱单、订单号、品牌、型号、序列号。只记识别需要的号码，不抄买家姓名和地址。不开设备、不开机。",
           "找线索不开机；不抄买家信息", "开箱内容照（含配件）；序列号 / IMEI 铭牌照（有就拍）"),
        _s("r02-3", "匹配和认领", "在识别窗口内（默认 30 天）按订单号、运单号、序列号请货主查；货主的联系人在系统里认领。认领后按 SOP-R03 继续。",
           "认领人是货主登记的联系人", "认领记录（系统）"),
        _s("r02-4", "到期移交", "到期没人认领：移交仓库方或合同指定的货主，拿签收。只有合同书面授权、并约定授权方承担责任时，才能清货或重新上架。任何情况下不销毁。",
           "移交有签收；没有书面授权不清货、不上架；不销毁", "交接单 / 证书照")],
     "flow": []},

    {"code": "SOP-R03", "title": "R03 初检 / 分拣", "category": "process",
     "description": "开箱、清点配件、判使用状态、核序列号、看缺陷和电池，决定要不要功能测试。计费 RET_INSPECT。",
     "purpose": "每件退货在动任何东西之前把状态记清楚：配件、使用状态、序列号、缺陷、电池。这是后面分级、测试和客户举证的基础。",
     "company": YUANBO, "skills": "技能 RET_RECEIVE 达到 L2；L1 在训 100 % 复检。",
     "fee": "RET_INSPECT：每件一次，初检完成时。标准工时 3 分钟 / 件，工资档 L1（建议值）。",
     "extra": "", "steps": [
        _s("r03-1", "开箱前确认", "确认外箱照已经拍了。货值达到视频门槛的，先开始录开箱视频（SOP-R04），再开外箱；拆开后发现商品是原厂封口、未开封的，可以停录（系统只要求已开封的件有视频）。",
           "没拍外箱照不开箱；要录像的先开录"),
        _s("r03-2", "开箱清点", "开箱，取出全部内容，对照商品页或装箱单清点主机和配件（充电器、线、说明书、原包装）。缺什么逐项记。",
           "缺件逐项记，不写「不全」", "开箱内容照（含配件）"),
        _s("r03-3", "判使用状态", "选一个：未开封（原厂封口完好）；开封未使用（封口破了，但没有使用痕迹，保护膜还在）；已使用（有使用痕迹、保护膜撕了、有指纹污渍或用户设置）；已翻新。拿不准就选更差的那个。",
           "拿不准选更差的；未开封必须原厂封口完好"),
        _s("r03-4", "核序列号", "拍序列号 / IMEI 铭牌，和订单记录（有的话）核对。序列号不同、型号不同、明显不是原厂件的，马上停，记「疑似调包」，交组长。",
           "序列号对不上不往下做", "序列号 / IMEI 铭牌照"),
        _s("r03-5", "看缺陷和电池", "看外观缺陷、进液痕迹。有电池的看有没有鼓包、破损、漏液；有就按锂电池停止规则处理。",
           "每处缺陷单独一张照片；电池异常先停", "缺陷照；电池状况照（有电池的）"),
        _s("r03-6", "记预处置和退货原因", "有平台预处置码的（例如 Amazon 移除单上的处置）照录；退货原因按客户给的选项选。", "预处置和原因照录，不改写"),
        _s("r03-7", "决定下一步", "系统按等级标准提示要不要功能测试（默认：电子类都测，未开封的不测）。要测的去 SOP-R05A，不用测的去分级（SOP-R06）。",
           "系统要求测试的不能跳过")],
     "flow": _flow(("start", "开箱前确认外箱照"), ("action", "开箱清点、判使用状态、核序列号"),
                   ("decision", "电池异常？", "停下，转 SOP-RBAT", "继续"), ("decision", "序列号对得上？", "继续", "停，记疑似调包，交组长"),
                   ("decision", "等级标准要求测试？", "SOP-R05A 功能测试", "SOP-R06 分级"), ("end", "初检完成")) },

    {"code": "SOP-R04", "title": "R04 拍照 / 开箱视频取证", "category": "process",
     "description": "按节点拍固定的照片组；已开封的高价值件拍开箱全程视频。计费 RET_PHOTO（每件照片组齐全时一次）、RET_VIDEO（每段视频）。",
     "purpose": "每件都有同样的照片组和时间戳，客户能拿来扣 Wertersatz、拒绝不实的保修索赔；我们能证明自己做对了。",
     "company": YUANBO, "skills": "技能 RET_RECEIVE 达到 L2。",
     "fee": "RET_PHOTO：每件一次，必拍照片组齐全时。RET_VIDEO：每段开箱视频一次。标准工时 1,5 分钟 / 件、3 分钟 / 段，工资档 L1（建议值）。",
     "extra": "视频门槛默认：已开封、货值 ≥ 500 €（建议值，客户可改）。", "steps": [
        _s("r04-1", "拍照规则", "在清洁、重新包装之前拍。光线够，背景干净，每张只拍一个对象。不拍人脸，不拍和这件无关的面单。",
           "照片组每件一样，不能这件拍、那件不拍"),
        _s("r04-2", "必拍照片组", "收货：外箱（含面单）、封口。初检：开箱内容（含配件）、序列号 / IMEI 铭牌（有的）、每个缺陷、电池状况（有电池的）。测试：测试记录。包装完成：包装和标签。销毁 / 回收：销毁前照片、交接单。系统按等级标准检查，缺了不让走下一步。",
           "缺照片不往下做", "照片组齐全（系统）"),
        _s("r04-3", "开箱视频", "货值达到门槛的：先开录再开外箱，从完整外箱和面单开始，一镜到底拍到取出全部内容和序列号，中间不剪、不停。里面是原厂封口、未开封的商品，系统不要求视频。",
           "一镜到底；先拍外箱和面单", "开箱全过程视频"),
        _s("r04-4", "面单和个人数据", "面单上的姓名、地址只在照片里，不抄写；给客户的链接由系统给面单打码。设备屏幕上的个人内容不拍。",
           "不拍设备里的个人内容"),
        _s("r04-5", "上传和核对", "上传后在 PDA 看照片组是否齐全，看不清的重拍。照片组齐全时系统记 RET_PHOTO（每件一次）。",
           "看不清的重拍", "照片记录（系统，带哈希）")],
     "flow": []},

    {"code": "SOP-R05A", "title": "R05a 功能测试 / 分流（脚本化，不做电子故障诊断）", "category": "quality",
     "description": "按品类脚本测试、查锁、读电池健康度，判通过 / NTF / 不通过并分流。不做 R05b 电子故障诊断。计费 REP_TEST；修不好或报价被拒时按合同收 REP_DIAG。",
     "purpose": "大部分退货没有故障。用固定脚本快速分出「通过 / 查无故障（NTF）/ 不通过」，好的去分级，坏的按客户规则去换模块维修、退供应商或判 D。",
     "company": CDW, "skills": "技能 FUNC_TEST（功能测试）达到 L2；ESD 培训有效（在 ESD 工位做的）。",
     "fee": "REP_TEST：每件一次，测试记录完成时。REP_DIAG：只在框架合同明确约定、并且修不好或客户拒绝报价时收，只按本 SOP 的范围。标准工时 12 分钟 / 件（REP_DIAG 20 分钟），工资档 L2（建议值）。",
     "extra": "不做：电子故障诊断（R05b）——不测电路、不拆主板、不找元件级故障。脚本测不出原因的，记到模块级的故障代码为止。", "steps": [
        _s("r05a-1", "开测前检查", "ESD 工位先做腕带测试。确认测试软件和脚本版本是系统里写的版本。看设备有没有进液、电池是否正常；进液的不通电，交组长作 D 候选；电池异常按停止规则。",
           "电池异常、进液的不通电；脚本版本对"),
        _s("r05a-2", "接电开机", "用工位上规格对的充电器或电源开机；接市电的设备只插带漏电保护的测试插座。不开机的按脚本强制重启一次，还不开机就记「不开机」。",
           "不用来路不明的充电器；不拆机"),
        _s("r05a-3", "跑诊断脚本", "按品类脚本逐项测：屏幕、触摸、按键、摄像头、扬声器、麦克风、接口、无线、传感器等，每项选通过或不通过。",
           "按脚本顺序做，不跳项", "测试记录（截图或文件照片）"),
        _s("r05a-4", "查锁和身份", "手机、平板、电脑：查激活锁（iCloud）、Google FRP、MDM、黑名单；核对设备里显示的序列号 / IMEI 和铭牌一致。有锁的记锁状态，不尝试绕过。",
           "绝不尝试解锁或绕过；序列号不一致就停", "锁状态截图"),
        _s("r05a-5", "电池健康度", "有电池的读电池健康度 %（系统设置或诊断软件），记数字。", "低于 80 % 的照记（翻新渠道的门槛）"),
        _s("r05a-6", "判结果", "通过；NTF（客户说坏，按脚本测不出问题）；不通过（选模块级故障代码，例如屏幕、电池、充电口、按键）。不通过的不再往下找原因。",
           "通过和 NTF 要有完整测试记录；不通过只记到模块级"),
        _s("r05a-7", "数据检查", "只看有没有用户数据（账户还登录着、有存储内容）。有的转数据擦除（SOP-R11）。不打开相册、文件、聊天。", "不浏览内容"),
        _s("r05a-8", "交下一步", "通过 / NTF → 分级（SOP-R06）。不通过 → 按客户规则：保修内的按客户规则（修 / 换新 / 退供应商）；保修外的先报价，客户批准（或在客户事先给的批准额度内）后换模块维修（SOP-R09）；修不划算或有安全风险的判 D 候选。",
           "没有批准不开修")],
     "flow": _flow(("start", "开测前检查"), ("decision", "电池正常、没进液？", "接电开机，跑脚本", "不通电：电池转 SOP-RBAT，进液交组长"),
                   ("action", "查锁、读电池健康度"), ("decision", "通过或 NTF？", "SOP-R06 分级", "记模块级故障代码"),
                   ("decision", "客户批准换模块维修？", "SOP-R09 换模块维修", "退供应商 / 判 D（按客户规则）"), ("end", "测试记录完成"))},

    {"code": "SOP-R06", "title": "R06 分级（A–D + 使用状态）", "category": "quality",
     "description": "按客户的等级标准定 A–D，渠道由使用状态决定，选处置；销毁、拆件、回收、捐赠要客户审批。计费 RET_GRADE。",
     "purpose": "同一件货不管谁分，结果都一样；不把开封的当新品卖（UWG 风险），不把有锁或数据没擦的货放出去。",
     "company": YUANBO, "skills": "技能 RET_GRADING（外观分级）达到 L2：通过标准样件校准，评级一致率达到和客户约定的目标。",
     "fee": "RET_GRADE：每件一次，分级完成时。标准工时 2 分钟 / 件，工资档 L2（建议值）。",
     "extra": "", "steps": [
        _s("r06-1", "拿对标准", "PDA 显示这件适用的等级标准和版本（客户或工作包有自己的就用自己的）。不熟的品类问组长，不凭感觉。",
           "用系统显示的标准版本"),
        _s("r06-2", "看外观", "在工位灯下、30–50 厘米距离看正面、背面、四边和屏幕（有的），和这个等级的标准样件比。",
           "和标准样件比，不和上一件比"),
        _s("r06-3", "定等级", "A 完好可售；B 处理后可卖；C 要翻新或换模块维修；D 不可修 / 报废 / 拆件。功能测试不通过的不能给 A 或 B。",
           "拿不准给低一级；功能不通过不能是 A / B"),
        _s("r06-4", "确认使用状态和渠道", "渠道由使用状态定，系统自动带出：未开封 → 新品；开封未使用 → 开封品 / B-Ware（不缩短保修期）；已使用 → 二手；已翻新 → 翻新渠道。有锁、数据没擦的不能进任何销售渠道。",
           "开封的不能走新品渠道；有锁或数据没擦的不放行"),
        _s("r06-5", "选处置", "系统给默认处置（A 重新上架、B 换标重包、C 翻新、D 回收）。改处置要写原因。销毁、拆件、回收、捐赠要等客户审批人批准。",
           "销毁没有审批不放行"),
        _s("r06-6", "抽检和校准", "L2 每天被抽 10–20 %，L1 全部复检。抽检不一致的由审核员定最终等级，原分级人复训。不一致不扣钱。",
           "", "抽检记录（系统）")],
     "flow": _flow(("start", "拿对等级标准"), ("action", "看外观、和标准样件比"), ("decision", "功能测试通过或没要求测？", "可以给 A / B", "只能给 C / D"),
                   ("action", "使用状态决定渠道"), ("decision", "处置要审批（销毁 / 拆件 / 回收 / 捐赠）？", "等客户审批人", "按默认处置"), ("end", "分级完成"))},

    {"code": "SOP-R07", "title": "R07 换标 / 重新包装", "category": "process",
     "description": "按处置指令换标、扫码核对、重新包装、拍包装完成照。计费 RELABEL、REPACK（材料另计）。",
     "purpose": "换上的标签一定对，包装能保护货物，法定标识不被盖住。",
     "company": YUANBO, "skills": "技能 RET_RECEIVE 达到 L2。",
     "fee": "RELABEL：每件一次，换标完成时，0,5 分钟 / 件。REPACK：每件一次，包装完成时，3 分钟 / 件，包装材料另计。工资档 L1（建议值）。",
     "extra": "", "steps": [
        _s("r07-1", "核对指令", "按处置指令（换标重包）拿件，核对 SKU / FNSKU 和新标签内容来自系统指令。包装材料由我们提供的，确认客户的 LUCID 号在档。",
           "标签内容来自系统指令，不手写"),
        _s("r07-2", "去旧标", "撕掉或盖住旧条码标签。不要盖住 CE 标志、安全警告、制造商信息和序列号。", "不盖法定标识和序列号"),
        _s("r07-3", "贴新标", "打印新标签，贴在规定位置，扫码核对（系统抽样核对）。扫不出的重打。", "扫码结果和指令一致"),
        _s("r07-4", "重新包装", "原包装能用的放回；破了的换尺寸合适的纸箱，加缓冲。配件按清单放回。有电池的按电池运输要求包装，标识由受过 ADR 1.3 培训的人确认。",
           "配件齐全；不同件的配件不混", "包装完成照（含标签）"),
        _s("r07-5", "完成", "在 PDA 点完成，放到上架或出库位，扫库位确认。")],
     "flow": []},

    {"code": "SOP-R08", "title": "R08 清洁 / 外观翻新（不拆机）", "category": "quality",
     "description": "断电后清洁、做不拆机的外观处理、复检重新分级。要换外壳、屏幕等部件的转 SOP-R09。计费 CLEAN（复检通过时）。",
     "purpose": "让 B / C 级的货在不拆机、不换件的前提下提一级或能卖。",
     "company": YUANBO + "；要换件的转 CDW 换模块维修（SOP-R09）",
     "skills": "技能 FUNC_TEST（测试与翻新）达到 L2。",
     "fee": "CLEAN：每件一次，复检通过时。标准工时 6 分钟 / 件，工资档 L2（建议值）；清洁材料另计。",
     "extra": "翻新费预计超过客户上限的，先问再做。", "steps": [
        _s("r08-1", "确认可以清洁", "按处置指令拿件。电池异常、进液的不做。断电，拔掉电源和数据线。", "断电后才清洁；电池异常先停"),
        _s("r08-2", "清洁", "用客户批准的清洁剂和无绒布：喷在布上，不直接喷设备；接口用软刷；不用刀片刮。", "液体不进接口和缝隙"),
        _s("r08-3", "外观处理", "只做不拆机的处理：去胶印、擦污渍、贴客户提供或批准的新保护膜。要换外壳、屏幕等部件的不在这里做，转 SOP-R09。",
           "不拆机；不换件"),
        _s("r08-4", "复检", "清洁后重新看外观，按标准重新分级（SOP-R06）；需要时重新开机测试。复检通过才记 CLEAN。",
           "复检通过才记完成", "按客户要求拍清洁后照片（默认不强制）")],
     "flow": []},

    {"code": "SOP-R09", "title": "R09 换模块维修（不焊接、不做元件级）", "category": "process",
     "description": "客户批准后只换可插拔的模块或组件，记备件来源和工时，修后测试。不焊接、不拆主板元件、不做电子故障诊断。计费 REP_LABOR（15 分钟）、REP_PARTS 或 REP_FLAT_<类别>。",
     "purpose": "用批准的备件把坏的模块换掉，修好的货能再卖，每一步都能追溯。",
     "company": CDW, "skills": "技能 REPAIR_MODULE（换模块维修）达到 L2；ESD 培训有效。接市电的设备：至少 EuP，并在 EFK 监督下做。",
     "fee": "REP_LABOR：按实际计时，账单按 15 分钟取整（工资不取整），标准 15 分钟一个时间块，工资档 L2（建议值）。REP_PARTS：备件按采购价加 handling %，客户提供的件不加价。按维修类别包干的用 REP_FLAT_<类别>（修好才收全价）。",
     "extra": "范围：只换可直接插拔的模块或组件（屏幕总成、电池模块、充电口小板、按键排线、外壳、风扇等）。不做：焊接、拆主板元件、测电路、电子故障诊断（R05b）。只用客户批准的备件清单里的件，不改规格、不换不同型号的件、不刷改功率或温控的固件（否则可能变成「制造商」）。", "steps": [
        _s("r09-1", "开工条件", "有维修单和客户批准（批准的报价，或在客户事先给的批准额度内）；ESD 腕带测试通过；备件在客户批准的清单里，有来源记录（采购件 / 客户提供件 / 经客户批准的拆件）。",
           "没批准不开工；不在批准清单的备件不用"),
        _s("r09-2", "安全准备", "断开电源；有电池的先按厂商维修资料断开电池连接器。电池异常按停止规则。接市电的设备只由 EuP 在 EFK 监督下拆装，修好后必须做电气安全测试（SOP-R10）。",
           "断电、断电池后再开壳"),
        _s("r09-3", "拆换模块", "按厂商维修资料或客户给的步骤拆下坏的模块、装上新的；螺丝、卡扣、屏蔽件按原样装回。",
           "不焊接；不拆主板元件；不改规格"),
        _s("r09-4", "记录备件和工时", "在维修单上扫备件：编号、批次、来源。换下的旧件拍照、贴标，按客户指示保存或回收。工时由系统计时。",
           "每个备件都有来源和批次", "维修后照片（换下的件和换上的件）"),
        _s("r09-5", "修后测试", "跑一遍 SOP-R05A 的诊断脚本。不通过的在客户批准范围内最多再换一次，还不通过就判 D 候选，交组长。",
           "修后测试通过才往下", "测试记录（截图或文件照片）"),
        _s("r09-6", "交下一步", "接市电的 → SOP-R10 电气安全测试（EFK 放行）；有用户数据的 → SOP-R11；然后重新分级（SOP-R06，使用状态改为「已翻新」）。")],
     "flow": _flow(("start", "维修单 + 客户批准"), ("decision", "备件在批准清单、有来源？", "断电、断电池", "不开工，找组长"),
                   ("action", "拆换可插拔模块（不焊接）"), ("decision", "修后脚本测试通过？", "继续", "再换一次或判 D 候选"),
                   ("decision", "接市电的设备？", "SOP-R10 电气安全测试", "SOP-R06 重新分级"), ("end", "维修完成"))},

    {"code": "SOP-R10", "title": "R10 维修后电气安全测试（VDE 0701）", "category": "safety",
     "description": "接市电的维修设备按 DIN EN 50678（VDE 0701）测试，只由 EFK 放行。计费 REP_SAFETY（每台）；员工不计件。",
     "purpose": "修过的电器在出门前证明电气安全，测试记录可以追溯到仪器和放行人。",
     "company": CDW, "skills": "法定角色 EFK（Elektrofachkraft），或书面限定范围内的 EFKffT；EuP 只能用直接给出合格 / 不合格的仪器协助，不能放行。",
     "fee": "REP_SAFETY：每台一次，测试记录完成时。标准工时 10 分钟 / 台，工资档 EFK（建议值）。这是安全步骤：员工按时薪，不设件数指标。",
     "extra": "", "steps": [
        _s("r10-1", "开测前", "确认操作和放行的人是 EFK（或书面限定范围内的 EFKffT）。测试仪在校准期内：看仪器编号和校准到期日。",
           "仪器校准过期不测；放行人是 EFK"),
        _s("r10-2", "目检", "看外壳、电源线、插头、标识。有损坏的不通电，直接判不合格。", "目检不过不通电"),
        _s("r10-3", "测试", "按 DIN EN 50678（VDE 0701）和仪器的测试程序做：保护导体电阻（I 类设备）、绝缘电阻、保护导体电流或接触电流，然后功能测试。",
           "不跳项；测不了的项写原因", "测试记录（仪器编号、校准到期日、测量值、结果）"),
        _s("r10-4", "判定和放行", "合格：EFK 在系统里放行。不合格：回到 SOP-R09 或判 D。", "不合格不能放行", "测试记录文件"),
        _s("r10-5", "不赶时间", "安全测试按时间做，不设件数指标，不和别人比快。")],
     "flow": []},

    {"code": "SOP-R11", "title": "R11 数据擦除和证书", "category": "process",
     "description": "有 AVV 才开工；不看内容；认证软件擦除、验证、逐台出证书；验证不过就物理销毁存储介质。计费 DATA_WIPE、MEDIA_DESTROY。",
     "purpose": "退回设备里的个人数据彻底清掉，每台有证书；我们不看、不留任何内容。",
     "company": CDW, "skills": "技能 DATA_WIPE（数据擦除，要有培训记录）达到 L2，并签过数据保密承诺（DATA_CONFIDENTIALITY）。",
     "fee": "DATA_WIPE：每台一次，证书生成时，6 分钟 / 台（只算人工，擦除软件许可算材料）。MEDIA_DESTROY：每件一次，销毁记录完成时，3 分钟 / 件。工资档 L2（建议值）。",
     "extra": "默认擦除标准：NIST SP 800-88 Rev. 2「Purge」（手机 / 平板用厂商的加密擦除加认证软件验证），验证不过就按 DIN 66399 物理销毁存储介质（建议值，客户可另定）。没有委托方签的 AVV 不开工。", "steps": [
        _s("r11-1", "开工条件", "确认委托方（卖家）已签 AVV；本人签过保密承诺、受过擦除培训；有客户定的擦除标准，没定的用默认标准。",
           "没有 AVV 不开工"),
        _s("r11-2", "不看内容", "不打开、不浏览、不复制设备里的任何内容，不连自己的手机或电脑。屏幕上看到个人内容的，不拍、不记，直接擦。",
           "只检查有没有数据"),
        _s("r11-3", "擦除", "用认证擦除软件（或厂商的加密擦除 + 恢复出厂，再用软件验证）按标准擦。还有账户锁的不能擦，退回 SOP-R05A 记锁状态。",
           "只恢复出厂设置不算擦除"),
        _s("r11-4", "验证和证书", "软件验证通过后生成逐台证书：序列号 / IMEI、介质类型、方法、工具和版本、标准、验证结果、操作人工号、时间、哈希或签名、批次号。",
           "证书字段齐全", "擦除证书"),
        _s("r11-5", "验证不过", "能拆的存储介质拆下来，交物理销毁（DIN 66399，按客户定的安全等级）；不能拆的整机按客户审批处理。记 MEDIA_DESTROY，拿销毁记录。",
           "验证不过的介质不离开隔离区", "销毁记录"),
        _s("r11-6", "疑似泄露", "擦不掉、或发现设备被别人看过的，马上报组长，组长当天报客户（可能是数据泄露）。")],
     "flow": []},

    {"code": "SOP-R12", "title": "R12 退回供应商 / 退回中国（RTV）", "category": "process",
     "description": "按书面 RTV 指令拣出、装箱、交接；损坏电池不走普通快递。计费 RTV（每单），运费按实际。",
     "purpose": "退回的货件数、序列号和单证对得上，交接有签收。",
     "company": YUANBO, "skills": "技能 DISPOSAL（处置审批与交接）达到 L2；有电池的包装由持 ADR 1.3 培训记录的人确认。",
     "fee": "RTV：每单一次，交接时，8 分钟 / 单，工资档 L1（建议值）；运费按实际另计。",
     "extra": "", "steps": [
        _s("r12-1", "核对指令", "只按客户的书面 RTV 指令做（单号、件数、序列号）。没有书面指令不做。", "有书面指令"),
        _s("r12-2", "拣出核对", "逐件扫码拣出，和指令核对序列号和件数。", "件数、序列号和指令一致"),
        _s("r12-3", "装箱", "按承运要求装箱。有锂电池的按电池运输规定包装和贴标；损坏电池按 SOP-RBAT，不走普通快递。", "损坏电池不走普通快递"),
        _s("r12-4", "单证", "打印装箱单。出口单证由卖家或其代理办；我们只提供检验记录（发现的缺陷、未使用证明、和进口单证的对应）。",
           "", "装箱单照"),
        _s("r12-5", "交接", "交给承运人，拿交接签收，系统里完成 RTV。", "", "交接单 / 证书照")],
     "flow": []},

    {"code": "SOP-R13", "title": "R13 清货批次准备", "category": "process",
     "description": "按等级和使用状态组批、贴批次标签、出批次清单；有缺陷的单独成批并写明。计费 LIQ_PREP（每托）。",
     "purpose": "清货批次的描述和实物一致，买家不会因为「描述不符」退回或索赔。",
     "company": YUANBO, "skills": "技能 DISPOSAL 达到 L2。",
     "fee": "LIQ_PREP：每托一次，批次清单完成时，20 分钟 / 托，工资档 L1（建议值）。",
     "extra": "", "steps": [
        _s("r13-1", "组批", "按客户指令组批：同一等级、同一使用状态放一批。没修的 C 级、有缺陷的单独成批。", "有缺陷的不混进可售批次"),
        _s("r13-2", "批次标签", "打批次标签（批次号、等级、件数）。「待修 / 有缺陷」的批次在标签和清单上写清楚。", "有缺陷批次必须标明"),
        _s("r13-3", "批次清单", "系统生成批次清单（SKU、件数、等级、使用状态、缺陷说明），不含买家信息。有锁的、数据没擦的不能进批次。",
           "有锁或数据没擦的不进批次", "批次清单"),
        _s("r13-4", "打托交接", "打托、缠膜、贴批次标签，拍托盘照，等客户放行。", "", "包装完成照（含标签）")],
     "flow": []},

    {"code": "SOP-R14", "title": "R14 销毁 / 回收（客户审批后）", "category": "process",
     "description": "只有客户审批后才做；先判定产品还是废物；只交认证处理厂或回收体系，拿交接单。计费 DESTROY；第三方处置费按实际转给客户。",
     "purpose": "能用的货不被销毁；必须处理掉的有审批、有去向、有交接单。",
     "company": YUANBO, "skills": "技能 DISPOSAL 达到 L2。",
     "fee": "DESTROY：每件一次，有审批、有交接单时，2 分钟 / 件，工资档 L2（建议值）；处置费按实际另计。",
     "extra": "默认不允许销毁：必须有原因和客户审批人。服装、鞋类先查 ESPR 的销毁禁令；能卖、能修、能捐的先走那些路。", "steps": [
        _s("r14-1", "审批", "确认系统里有原因和客户审批人的批准。没有就不动。", "没有审批不动"),
        _s("r14-2", "产品还是废物", "在系统里记判定：客户决定丢弃的才是废物。电器废物只交认证初级处理厂（EBA）或回收体系；电池单独交电池回收。",
           "判定写进系统"),
        _s("r14-3", "销毁前", "拍销毁前照片。有存储的先完成数据擦除或介质销毁（SOP-R11）。", "有存储的先擦除", "销毁 / 回收前照片"),
        _s("r14-4", "交接", "交给认证处理厂，拿交接单或证书，扫进系统。", "", "交接单 / 证书照"),
        _s("r14-5", "记去向", "系统记每件的去向和原因。")],
     "flow": []},

    {"code": "SOP-RBAT", "title": "RBAT 锂电池判定与隔离（贯穿所有步骤）", "category": "safety",
     "description": "发现电池鼓包、破损、漏液、发热：停、隔离、登记，由受过 ADR 1.3 培训的人判定和包装。计费 BATT；员工不计件。",
     "purpose": "损坏的锂电池不起火、不伤人，运输合规。",
     "company": "跟着发现它的那一步的工作包走：收货、初检时发现 → " + YUANBO + "；测试、维修时发现 → " + CDW,
     "skills": "发现和隔离：所有人。判定和包装：技能 BATTERY（锂电池处理，ADR 1.3 培训记录）。",
     "fee": "BATT：每件一次，判定完成时。标准工时 10 分钟 / 件，工资档 L2（建议值）。这是安全步骤：员工按时薪，不设件数指标。",
     "extra": "", "steps": [
        _s("rbat-1", "发现就停", "发现电池鼓包、破损、漏液、发热、冒烟或焦味：停下当前作业；不开机、不充电、不拆、不挤压、不刺破。",
           "不开机、不充电"),
        _s("rbat-2", "隔离", "戴防护手套，把设备（或电池）放进防火袋、沙箱或电池安全柜，送到电池隔离位，远离可燃物。已经冒烟或起火：报警、疏散、用现场的灭火器材，不搬正在冒烟的电池。",
           "只放电池隔离位"),
        _s("rbat-3", "登记", "在 WMS 记电池状态（损坏 / 鼓包），拍电池状况照。这一件的其他步骤暂停。", "", "电池状况照"),
        _s("rbat-4", "判定和包装", "由受过 ADR 1.3 培训的人判定（损坏 / 严重缺陷），按危险品负责人的指示用规定的包装和标记。损坏电池不走普通快递。",
           "只由有 ADR 1.3 培训记录的人判定和包装"),
        _s("rbat-5", "去向", "按客户指令：退回货主、交电池回收体系或认证处理厂，拿交接单。系统记 BATT。", "", "交接单 / 证书照"),
        _s("rbat-6", "不赶时间", "安全步骤按时间做，不设件数指标。")],
     "flow": _flow(("start", "发现电池异常"), ("action", "停下：不开机、不充电、不拆"), ("decision", "冒烟或起火？", "报警、疏散、灭火器材", "放防火袋 / 沙箱，送隔离位"),
                   ("action", "WMS 登记电池状态、拍照"), ("action", "ADR 1.3 培训人员判定和包装"), ("end", "按客户指令交接"))},
]


def intro_text(t: dict) -> str:
    lines = [f"目的：{t['purpose']}",
             "范围：只换模块。元件级维修、焊接、电子故障诊断（R05b）不做。",
             f"默认由谁做：{t['company']}。{COMPANY_NOTE}",
             f"所需资质：{t['skills']}",
             f"计费 / 作业代码：{t['fee']}"]
    if t.get("extra"):
        lines.append(t["extra"])
    lines += [BATTERY_STOP, DATA_RULE, AUEG_RULE, NO_DEDUCTION, TEMPLATE_NOTE]
    return "\n".join(lines)


def content_json(t: dict) -> str:
    """The shenyisop-v1 body the SOP editor reads and writes (frontend/src/pages/Sop.jsx)."""
    return json.dumps({"format": "shenyisop-v1", "intro": intro_text(t), "steps": t["steps"], "flowchart": t.get("flow") or [],
                       "audience_roles": AUDIENCE}, ensure_ascii=False)


def seed_reverse_sop_templates(db: Session) -> int:
    """Create the templates that were never seeded (by code) as unpublished, inactive working copies. Returns how many
    were added. Never touches an existing document; a code seeded once is never created again (even when a QA lead
    renamed it). Concurrent startups: the first one holds the marker row, the other one skips. Caller commits."""
    from backend.models.personnel import SopDocument
    from backend.models.system_setting import SystemSetting
    from backend.services.sop_revisions import TEMPLATE_AUTHOR

    marker = db.scalar(select(SystemSetting).where(SystemSetting.key == MARKER_KEY).with_for_update())
    if marker is None:
        try:
            with db.begin_nested():
                marker = SystemSetting(key=MARKER_KEY, value="[]", updated_by="系统")
                db.add(marker)
                db.flush()
        except IntegrityError:
            return 0   # another process is seeding right now
    try:
        done = set(json.loads(marker.value or "[]"))
    except (TypeError, ValueError):
        done = set()
    existing = {c.strip().upper() for c in db.scalars(select(SopDocument.code).where(SopDocument.code.is_not(None))).all() if c}
    added = 0
    for t in TEMPLATES:
        code = t["code"]
        if code in done:
            continue
        done.add(code)
        if code in existing:
            continue
        db.add(SopDocument(title=t["title"], category=t["category"], language="zh", warehouse_code=None,
                           description=t["description"], content=content_json(t), version="—", code=code, required=False,
                           is_active=False, created_by=TEMPLATE_AUTHOR))
        added += 1
    marker.value = json.dumps(sorted(done), ensure_ascii=False)
    db.flush()
    return added

