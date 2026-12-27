"""The checks of the agents (services/agents.py). Each one reads, never writes, and returns findings: what is the matter,
which agent looks after it, whom it waits for. Texts name people and what is missing — no pay, tax or bank data."""
from __future__ import annotations

import os
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.services import statutory as S
from backend.services.agents import Check, Context, Finding, backup_off, steps


def _who(e: Employee) -> str:
    return f"{e.name}（{e.emp_no}）"


def _when(days: int) -> str:
    return f"已过期 {-days} 天" if days < 0 else ("今天到期" if days == 0 else f"{days} 天后到期")


def _own_active(db: Session):
    return select(Employee).where(Employee.status == "active", func.coalesce(Employee.source_type, "own") == "own")


# ── 人事智能体 ─────────────────────────────────────────────────────────────────

PERMIT_WINDOW = 42
ID_WINDOW = 30
CONTRACT_WINDOW = 30
FIRST_DAY_WITHIN = 3


def permits(db: Session, ctx: Context) -> list[Finding]:
    out = []
    for e in db.scalars(_own_active(db).where(Employee.permit_valid_until.is_not(None),
                                              Employee.permit_valid_until <= ctx.today + timedelta(days=PERMIT_WINDOW))).all():
        if (e.permit_type or "") in ("", "not_required"):
            continue
        days = (e.permit_valid_until - ctx.today).days
        out.append(Finding(
            key=f"hr.permit:{e.id}:{e.permit_valid_until.isoformat()}",
            title=f"{_who(e)}的工作许可{_when(days)}（{e.permit_valid_until.isoformat()}）",
            detail=("许可过期后不能再派工。请本人尽早到外国人管理局申请延期，把新的许可交给人事，人事在人事档案里更新有效期。"
                    if days >= 0 else "许可已经过期：在交来新的许可前不能派工。请人事马上联系本人，并告诉驻仓经理。"),
            route="role:hr", severity="high" if days <= 14 else "medium", employee=e.id, warehouse=e.primary_warehouse,
            href=f"/employees/{e.id}", due_days=2 if days <= 14 else 7))
    return out


def id_documents(db: Session, ctx: Context) -> list[Finding]:
    out = []
    for e in db.scalars(_own_active(db).where(Employee.id_valid_until.is_not(None),
                                              Employee.id_valid_until <= ctx.today + timedelta(days=ID_WINDOW),
                                              Employee.id_valid_until >= ctx.today - timedelta(days=90))).all():
        days = (e.id_valid_until - ctx.today).days
        out.append(Finding(key=f"hr.id:{e.id}:{e.id_valid_until.isoformat()}",
                           title=f"{_who(e)}的身份证件{_when(days)}（{e.id_valid_until.isoformat()}）",
                           detail="请本人交新的证件号和有效期，人事在人事档案里更新。", route="role:hr", severity="low",
                           employee=e.id, href=f"/employees/{e.id}", due_days=7))
    return out


def contracts(db: Session, ctx: Context) -> list[Finding]:
    from backend.models.personnel import EmployeeContract
    out = []
    rows = db.execute(select(EmployeeContract, Employee).join(Employee, Employee.id == EmployeeContract.employee_id).where(
        EmployeeContract.status == "active", EmployeeContract.end_date.is_not(None),
        EmployeeContract.end_date >= ctx.today, EmployeeContract.end_date <= ctx.today + timedelta(days=CONTRACT_WINDOW),
        Employee.status == "active")).all()
    for contract, e in rows:
        days = (contract.end_date - ctx.today).days
        out.append(Finding(key=f"hr.contract:{contract.id}:{contract.end_date.isoformat()}",
                           title=f"{_who(e)}的合同 {contract.end_date.isoformat()} 到期（还有 {days} 天）：续签还是结束？",
                           detail="续签：在人事档案里新签一份合同。结束：在人事档案里办离职，最后一天就是合同到期日。"
                                  "两样都不做，到期后这个人就没有有效合同，派工会被拦下。",
                           route="role:hr", kind="decision", severity="high" if days <= 7 else "medium",
                           employee=e.id, warehouse=e.primary_warehouse, href=f"/employees/{e.id}", due_days=3 if days <= 7 else 7))
    return out


def _site_part(blocker: str) -> bool:
    """Trainings and protective equipment are done at the site; creating the task list, the contract and the papers
    are HR's."""
    if blocker.startswith("尚未建立入职任务"):
        return False
    return "培训" in blocker or "安全用品" in blocker


def first_days(db: Session, ctx: Context) -> list[Finding]:
    from backend.services.hr_readiness import employee_assignment_readiness
    out = []
    for e in db.scalars(_own_active(db).where(Employee.join_date.is_not(None), Employee.join_date >= ctx.today,
                                              Employee.join_date <= ctx.today + timedelta(days=FIRST_DAY_WITHIN))).all():
        blockers = employee_assignment_readiness(db, e.id, e.join_date)["blockers"]
        if not blockers:
            continue
        when = "今天" if e.join_date == ctx.today else ("明天" if e.join_date == ctx.today + timedelta(days=1) else f" {e.join_date.isoformat()} ")
        severity = "high" if e.join_date <= ctx.today + timedelta(days=1) else "medium"
        site = [b for b in blockers if _site_part(b)]
        office = [b for b in blockers if not _site_part(b)]
        code = (e.primary_warehouse or "").upper()
        if site and not code:
            office, site = office + site, []
        if office:
            out.append(Finding(key=f"hr.first_day:{e.id}:hr", title=f"{_who(e)}{when}第一天上班，人事这边还差 {len(office)} 项",
                               detail="\n".join(f"· {b}" for b in office) + "\n不办好，第一次上班打卡会被拒。",
                               route="role:hr", severity=severity, employee=e.id, warehouse=code or None,
                               href="/prestart", due_days=1))
        if site:
            out.append(Finding(key=f"hr.first_day:{e.id}:site", agent="site",
                               handoff="培训和安全用品在现场办，交给现场智能体去找驻仓经理",
                               title=f"{_who(e)}{when}第一天在 {code} 上班，现场还差 {len(site)} 项（培训 / 安全用品）",
                               detail="\n".join(f"· {b}" for b in site) + "\n在「岗前准备」里这个人那一行点「办理」。不办好，第一次上班打卡会被拒。",
                               route=f"site:{code}", severity=severity, employee=e.id, warehouse=code,
                               href="/prestart", due_days=1))
    return out


def new_without_login(db: Session, ctx: Context) -> list[Finding]:
    out = []
    for e in db.scalars(_own_active(db).where(Employee.user_id.is_(None), Employee.join_date.is_not(None),
                                              Employee.join_date >= ctx.today - timedelta(days=30))).all():
        out.append(Finding(key=f"hr.no_login:{e.id}", title=f"新人{_who(e)}没有登录账号",
                           detail="没有账号就收不到入职材料的提醒，也不能用手机打卡（可以用现场平板刷工牌）。需要的话在用户管理里给他开账号，"
                                  "或者请驻仓经理代交入职材料。",
                           route="role:hr", severity="low", employee=e.id, warehouse=e.primary_warehouse,
                           href="/users", due_days=3))
    return out


# ── 现场智能体 ─────────────────────────────────────────────────────────────────

RECORDS_AFTER_DAYS = 3


def waiting_records(db: Session, ctx: Context) -> list[Finding]:
    from backend.models.operation import OperationLog
    rows = db.execute(select(OperationLog.warehouse_code, func.count(OperationLog.id), func.min(OperationLog.work_date)).where(
        OperationLog.status == "pending", OperationLog.work_date <= ctx.today - timedelta(days=RECORDS_AFTER_DAYS))
        .group_by(OperationLog.warehouse_code)).all()
    out = []
    for code, n, oldest in rows:
        code = (code or "").upper()
        if not code:
            continue
        out.append(Finding(key=f"site.records:{code}", title=f"{code} 有 {n} 条作业记录 {RECORDS_AFTER_DAYS} 天以上没审批（最早 {oldest.isoformat()}）",
                           detail="作业记录不审批，计件工资和给客户的账单都要等。到「作业记录」按仓库筛选，逐条核对后审批或驳回。",
                           route=f"site:{code}", warehouse=code, href=f"/operations?warehouse={code}", due_days=2))
    return out


def sites_without_lead(db: Session, ctx: Context) -> list[Finding]:
    from backend.services.org import office_codes
    offices = {c.upper() for c in office_codes(db)}
    staffed = dict(db.execute(select(func.upper(Employee.primary_warehouse), func.count(Employee.id)).where(
        Employee.status == "active", Employee.primary_warehouse.is_not(None)).group_by(func.upper(Employee.primary_warehouse))).all())
    out = []
    for w in db.scalars(select(Warehouse).where(func.coalesce(Warehouse.status, "active") == "active")).all():
        code = (w.code or "").upper()
        if code in offices or not staffed.get(code):
            continue
        route = steps(db, f"site:{code}")
        if route and route[0]["step"] == "lead":
            continue
        out.append(Finding(key=f"site.no_lead:{code}", title=f"{code}（{w.name}）有 {staffed[code]} 个在职的人，却没有驻仓经理",
                           detail="这个仓的事情（岗前准备、审批、到点下班）智能体找不到现场负责人，只能交给区域经理或运营总监。"
                                  "请在组织架构图里给这个仓任命驻仓经理，或者把驻仓经理账号绑定到这个仓。",
                           route="role:operations_director", kind="decision", warehouse=code, href="/org-chart", due_days=7))
    return out


# ── 工时结算智能体 ─────────────────────────────────────────────────────────────

CUTOFF_DAYS = 5
CLOSE_BY_DAY = 10


def _periods_near_cutoff(db: Session, ctx: Context) -> list[tuple[str, date]]:
    from backend.services import payroll_cycle
    out = []
    current = f"{ctx.today:%Y-%m}"
    for period in (payroll_cycle.shift_month(current, -1), current):
        _, end = payroll_cycle.month_range(period)
        if (end - ctx.today).days <= CUTOFF_DAYS and not payroll_cycle.is_closed(db, period):
            out.append((period, end))
    return out


def timesheets_before_cutoff(db: Session, ctx: Context) -> list[Finding]:
    from backend.models.timesheet import Timesheet
    from backend.services import payroll_cycle
    out = []
    for period, end in _periods_near_cutoff(db, ctx):
        start, _ = payroll_cycle.month_range(period)
        left = (end - ctx.today).days
        when = f"{left} 天后截止" if left > 0 else ("今天截止" if left == 0 else f"已过截止 {-left} 天")
        rows = db.execute(select(Timesheet.warehouse_code, Timesheet.approval_status, func.count(Timesheet.id)).where(
            Timesheet.work_date >= start, Timesheet.work_date <= end,
            Timesheet.approval_status.in_(("draft", "wh_pending", "fin_pending"))).group_by(Timesheet.warehouse_code, Timesheet.approval_status)).all()
        site, fin = defaultdict(int), 0
        for code, status, n in rows:
            if status == "fin_pending":
                fin += n
            elif code:
                site[code.upper()] += n
        for code, n in site.items():
            out.append(Finding(key=f"pay.ts_site:{period}:{code}", agent="site", handoff="工时要现场先审，交给现场智能体去找驻仓经理",
                               title=f"{period} 工资月（{when}）：{code} 还有 {n} 条工时没审",
                               detail="现场审完，财务才能审；截止前没审的工时进不了这个月的工资。到「工时记录」按仓库筛选审批。",
                               route=f"site:{code}", warehouse=code, severity="high" if left <= 1 else "medium",
                               href=f"/timesheets?warehouse={code}", due_days=1))
        if fin:
            out.append(Finding(key=f"pay.ts_fin:{period}", title=f"{period} 工资月（{when}）：{fin} 条工时等财务审批",
                               detail="到「工时记录」的「财务待审」页签审批；截止前没审的进不了这个月的工资。",
                               route="role:fin", severity="high" if left <= 1 else "medium", href="/timesheets", due_days=1))
    return out


def month_not_closed(db: Session, ctx: Context) -> list[Finding]:
    from backend.services import payroll_cycle
    if ctx.today.day < CLOSE_BY_DAY:
        return []
    previous = payroll_cycle.shift_month(f"{ctx.today:%Y-%m}", -1)
    if payroll_cycle.is_closed(db, previous):
        return []
    return [Finding(key=f"pay.month_open:{previous}", title=f"{previous} 工资月过了 {CLOSE_BY_DAY} 号还没锁定",
                    detail="工资税申报要在次月 10 日前交。请在「财务中心 › 工资月」核对后锁定，再导出给税务师。",
                    route="role:fin", severity="high", href="/finance", due_days=1)]


def statement_disputes(db: Session, ctx: Context) -> list[Finding]:
    from backend.models.time_audit import WorkTimeStatement
    out = []
    rows = db.execute(select(WorkTimeStatement, Employee).join(Employee, Employee.id == WorkTimeStatement.employee_id).where(
        WorkTimeStatement.status == "disputed", WorkTimeStatement.worker_action_at <= ctx.now - timedelta(days=2))).all()
    for st, e in rows:
        days = (ctx.now - st.worker_action_at).days
        out.append(Finding(key=f"pay.dispute:{st.id}", title=f"{_who(e)}对 {st.period} 的工时单提出异议，{days} 天没有处理",
                           detail="工人有异议的工时单要人事核实：核对打卡和工时记录，需要更正的走更正流程，然后重新出工时单。",
                           route="role:hr", employee=e.id, warehouse=e.primary_warehouse, href=f"/employees/{e.id}", due_days=2))
    return out


# ── 合规智能体 ─────────────────────────────────────────────────────────────────

FLAG_TEXT = {
    "assignment_limit_review": ("已到最长派遣期限", "high", "要么结束这次派遣，要么在法律允许的范围内换到别的客户。不处理就是违法派遣。"),
    "assignment_limit_soon": ("快到最长派遣期限", "medium", "在期限到之前决定：结束派遣、换客户，或者确认有集体合同允许更长期限并把协议存档。"),
    "equal_pay_review": ("已到同酬（Equal Pay）节点", "high", "从这个节点起工资要和客户那里同岗位的员工一样，请财务和人事核对工资。"),
    "equal_pay_soon": ("快到同酬（Equal Pay）节点", "medium", "节点到了以后工资要和客户那里同岗位的员工一样，请提前向客户要同岗位工资信息。"),
}


def aueg(db: Session, ctx: Context) -> list[Finding]:
    from backend.routers.hr_management import _aueg_episodes
    out = []
    for row in _aueg_episodes(db, ctx.reader):
        for flag in row["flags"]:
            if flag not in FLAG_TEXT:
                continue
            what, severity, todo = FLAG_TEXT[flag]
            out.append(Finding(
                key=f"law.aueg:{row['employee_id']}:{row['customer_id']}:{flag.rsplit('_', 1)[0]}",
                title=f"{row['employee_name']}（{row['emp_no']}）在 {row['warehouse_code']} 派遣已 {row['assignment_months']} 个月：{what}",
                detail=f"派遣从 {row['period_start']} 起算（中间断开不到 3 个月的合在一起算）。{todo}",
                route="role:hr", kind="decision", severity=severity, employee=row["employee_id"], warehouse=row["warehouse_code"],
                href="/hr-management", due_days=3 if severity == "high" else 7))
    return out


def obligations(db: Session, ctx: Context) -> list[Finding]:
    from backend.models.compliance import ComplianceObligation
    from backend.services.compliance_hub import DEPTS
    route_of = {"admin": "role:office_admin", "hr": "role:hr", "fin": "role:fin", "ops": "role:operations_director"}
    out = []
    for o in db.scalars(select(ComplianceObligation).where(ComplianceObligation.status == "open",
                                                           ComplianceObligation.next_due.is_not(None),
                                                           ComplianceObligation.next_due < ctx.today)).all():
        days = (ctx.today - o.next_due).days
        out.append(Finding(key=f"law.obligation:{o.id}:{o.next_due.isoformat()}",
                           title=f"合规必须项过期 {days} 天没完成：{o.title}",
                           detail=f"负责部门：{DEPTS.get(o.owner_dept, o.owner_dept)}，期限 {o.next_due.isoformat()}。"
                                  "做完在「外部顾问与合规 › 必须项」点「完成」并上传凭证；不适用的写明原因标「不适用」。",
                           route=route_of.get(o.owner_dept, "role:admin"), severity="high" if days > 30 else "medium",
                           href=f"/compliance-hub?open={o.id}", due_days=7))
    return out


def qualifications(db: Session, ctx: Context) -> list[Finding]:
    from backend.services import qualification as q
    out = []
    people = {e.id: e for e in db.scalars(select(Employee).where(Employee.status == "active")).all()}
    for row in q.expiring(db, ctx.today, 30, None, include_expired_days=30):
        e = people.get(row["employee_id"])
        if e is None:
            continue
        code = (e.primary_warehouse or "").upper()
        title = f"{_who(e)}的「{row['skill_name']}」{_when(row['days_left'])}（{row['valid_until']}）"
        detail = "到期后这项资质要求的活不能再派给他。安排复训或复核，结果录进「技能与资质」。"
        if code:
            out.append(Finding(key=f"law.skill:{row['employee_skill_id']}", agent="site", handoff="复训在现场安排，交给现场智能体去找驻仓经理",
                               title=title, detail=detail, route=f"site:{code}", warehouse=code, employee=e.id,
                               severity="high" if row["expired"] else "low", href="/skills", due_days=7))
        else:
            out.append(Finding(key=f"law.skill:{row['employee_skill_id']}", title=title, detail=detail, route="role:hr",
                               employee=e.id, severity="high" if row["expired"] else "low", href="/skills", due_days=7))
    return out


# ── 系统自检智能体 ─────────────────────────────────────────────────────────────

def backups(db: Session, ctx: Context) -> list[Finding]:
    if not backup_off():
        return []
    return [Finding(key="sys.backup_off", title="自动备份没有开：数据库只有托管平台自带的快照",
                    detail="系统自带每天一次的加密备份，但要两样东西才会开：一个存放备份的地方（例如 Cloudflare R2 存储桶或一块磁盘）"
                           "和一把加密密钥。决定放在哪里以后，在服务器的环境变量里设 BACKUP_ENCRYPTION_KEY 和 BACKUP_S3_*（或 BACKUP_LOCAL_DIR），"
                           "系统就每天自动备份。",
                    route="role:admin", kind="decision", severity="high", href="/admin-flows?tab=backups", due_days=7)]


JOB_NAMES = {
    "termination(s)": "离职生效", "contract pay switch(es)": "合同工资变更", "salary change(s)": "调薪生效",
    "staff change(s)": "人员变动生效", "clock correction follow-up(s)": "打卡更正跟进", "timesheet draft(s) from clock": "打卡生成工时草稿",
    "working-time statement(s)": "工时单生成", "compliance reminder(s)": "合规提醒", "assignment notice(s) sent": "派遣通知", "onboarding document follow-up(s)": "入职材料跟进",
    "missing-hours reminder(s) before the payroll cutoff": "截止前工时缺失提醒",
}


def jobs(db: Session, ctx: Context):
    if ctx.job_failures is None:
        return None            # no job results in this round (a round started by hand): leave the items as they are
    out = []
    for label, error in ctx.job_failures.items():
        if not error:
            continue
        out.append(Finding(key=f"sys.job:{label}", title=f"后台任务「{JOB_NAMES.get(label, label)}」出错，这一项现在没有自动执行",
                           detail=f"{label}: {error}"[:900], route="role:admin", severity="high", href="/agents", due_days=1))
    return out


def accounts(db: Session, ctx: Context) -> list[Finding]:
    out = []
    rows = db.execute(select(Employee, User).join(User, User.id == Employee.user_id).where(
        Employee.status == "active", User.is_active.is_(False))).all()
    for e, u in rows:
        out.append(Finding(key=f"sys.login_off:{e.id}", title=f"{_who(e)}在职，但登录账号 {u.username} 已停用",
                           detail="账号停用的人不能用手机打卡，也收不到消息。是忘了打开，还是这个人其实已经离开？"
                                  "在用户管理里打开账号，或者在人事档案里办离职。",
                           route="role:hr", severity="medium", employee=e.id, warehouse=e.primary_warehouse,
                           href="/users", due_days=3))
    linked = select(Employee.user_id).where(Employee.user_id.is_not(None))
    for u in db.scalars(select(User).where(User.role == "worker", User.is_active.is_(True), User.id.not_in(linked))).all():
        out.append(Finding(key=f"sys.worker_no_file:{u.id}", title=f"工人账号 {u.username}（{u.display_name}）没有对应的员工档案",
                           detail="没有员工档案的工人账号不能打卡、看不到工时和工资条。把它关联到花名册里的人，或者停用这个账号。",
                           route="role:hr", severity="low", href="/users", due_days=7))
    return out


CHECKS = [
    Check("hr.permit", "hr", "工作许可到期", permits),
    Check("hr.id", "hr", "身份证件到期", id_documents),
    Check("hr.contract", "hr", "合同到期", contracts),
    Check("hr.first_day", "hr", "新人第一天前还缺的", first_days),
    Check("hr.no_login", "hr", "新人没有登录账号", new_without_login),
    Check("hr.entry", "hr", "入职法定手续", S.entry_steps),
    Check("hr.hirer_address", "hr", "派遣客户缺地址", S.hirer_addresses),
    Check("hr.assignment_notice", "hr", "派遣通知发不出", S.assignment_notices),
    Check("hr.leaver_report", "hr", "离职报外国人管理局", S.leaver_reports),
    Check("hr.bem", "hr", "长病假后的重返岗位谈话", S.bem),
    Check("hr.night_exam", "hr", "夜班体检", S.night_exams),
    Check("hr.mass_dismissal", "hr", "集中解约申报", S.mass_dismissals),
    Check("site.records", "site", "作业记录没审批", waiting_records),
    Check("site.no_lead", "site", "仓库没有驻仓经理", sites_without_lead),
    Check("pay.timesheets", "pay", "截止前没审的工时", timesheets_before_cutoff),
    Check("pay.month_open", "pay", "工资月没锁定", month_not_closed),
    Check("pay.disputes", "pay", "工时单异议", statement_disputes),
    Check("law.aueg", "law", "派遣期限和同酬", aueg),
    Check("law.obligations", "law", "合规必须项过期", obligations),
    Check("law.skills", "law", "资质到期", qualifications),
    Check("law.average", "law", "平均每周工时", S.average_hours),
    Check("law.night_average", "law", "夜班员工平均工时", S.night_average),
    Check("law.rest_day", "law", "周日和节假日补休", S.rest_days),
    Check("law.free_sundays", "law", "每年 15 个不上班的周日", S.free_sundays),
    # sys.backup (backups) is off: the owner decided on 2026-11-21 not to set up the automatic backup for now, so the agent
    # does not keep asking. Put the line back when that changes: Check("sys.backup", "sys", "自动备份", backups),
    Check("sys.jobs", "sys", "后台任务", jobs),
    Check("sys.accounts", "sys", "账号和档案对不上", accounts),
]

if os.environ.get("AGENTS_DISABLED_CHECKS"):
    _off = {c.strip() for c in os.environ["AGENTS_DISABLED_CHECKS"].split(",")}
    CHECKS = [c for c in CHECKS if c.key not in _off]
