"""0.14 钱的几处小修：两张只读报表和「待归属清单」（实施总计划 3.1 · 0.14；A:0.5 / G05 / G16 / G20，K21，C§6.1 P0）。

· ``zero_piece_wms_jobs``：WMS 推来的作业任务（source=wms）已经关闭，但 HR 里找不到任何计件记录。HR 关闭 WMS 任务时
  不再写计件（routers/work_jobs._write_logs：「WMS 扫码都会到」），而拣货、打包在 WMS 里不写作业事件，所以这些件数在丢。
  过渡期（到 3.1 执行事件上线）由 Vorarbeiter 按这张表在「作业记录」补录（手工 / 班组批量录入，作业单号写任务号，带原因、
  留审计；补录走 operations.py 建核验的调用，0.8 之后承揽 / 服务不再给甲方建逐人核验）。
  「计件记录」= 同一个仓、任务那几天、任务上的人、同一作业类型（任务有类型时）的作业记录，或者作业单号就是任务号 /
  任务参考号的作业记录；件数 > 0，没有被驳回，不算现场任务自己写的记录（source=work_job）。
· ``unmatched_wms_actions``：HR 接入里「未匹配」的 WMS 动作（我们 WMS 的接入源推来、状态 unmatched），按仓 × 动作 ×
  原因汇总（条数、件数、日期范围），不列个人。
· ``unassigned_records`` / ``assign_record``：没挂工作包的工时、柜记录、作业记录，在作业日有工作包的现场。账单不再把它们
  自动算到甲方在这个仓唯一的工作包上（finance.InvoicePrices.resolve → 'unlinked'，不进草稿），改成在这里逐条人工归属：
  只能归到同一个仓、作业日生效的工作包，而且记录上的人那天派驻在这个工作包上（派遣和承揽不混用）。归属后核验生成新版本，
  下一次生成草稿按工作包价格计。现场任务的作业记录要在「现场派工 › 更正」给任务挂工作包（会重建整个任务的作业记录）。
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, true
from sqlalchemy.orm import Session

BERLIN = ZoneInfo("Europe/Berlin")
BILLED_PACKAGE_STATUSES = ("active", "paused", "completed")       # = finance._BILLED_PACKAGE_STATUSES
PLACEMENT_STATES = ("planned", "active", "completed")              # a completed placement still covers its past days
KIND_LABELS = {"timesheet": "工时", "container": "柜记录", "operation": "作业记录"}
MODEL_LABELS = {"aueg": "派遣", "werkvertrag": "承揽", "dienstvertrag": "服务"}


class GapError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _local_day(value: Optional[datetime]) -> Optional[date]:
    """The Berlin day of a naive UTC timestamp."""
    if value is None:
        return None
    return value.replace(tzinfo=ZoneInfo("UTC")).astimezone(BERLIN).date()


def _utc_bounds(date_from: date, date_to: date) -> tuple[datetime, datetime]:
    start = datetime.combine(date_from, time.min, BERLIN).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    end = datetime.combine(date_to + timedelta(days=1), time.min, BERLIN).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    return start, end


def _in_codes(column, codes: Optional[set[str]]):
    return true() if codes is None else func.upper(column).in_(sorted(codes) or [""])


# ── report 1: WMS jobs closed without any piece record ────────────────────────────────────────────────────────────────

def zero_piece_wms_jobs(db: Session, date_from: date, date_to: date, *, codes: Optional[set[str]] = None,
                        packages: Optional[set[int]] = None, with_names: bool = False) -> dict:
    """WMS jobs (source=wms) finished in [date_from, date_to] (Berlin days) without any piece record in HR. ``codes``:
    the caller's warehouses (None = all); ``packages``: a team leader's work packages (None = no limit)."""
    from backend.models.domain import WorkPackage
    from backend.models.employee import Employee
    from backend.models.operation import OperationLog
    from backend.models.work_job import WorkJob, WorkJobMember, WorkSession
    start, end = _utc_bounds(date_from, date_to)
    stmt = select(WorkJob).where(WorkJob.source == "wms", WorkJob.status == "done", WorkJob.finished_at >= start,
                                 WorkJob.finished_at < end, _in_codes(WorkJob.warehouse_code, codes))
    if packages is not None:
        stmt = stmt.where(WorkJob.work_package_id.in_(sorted(packages) or [-1]))
    rows, checked = [], 0
    for job in db.scalars(stmt.order_by(WorkJob.finished_at, WorkJob.id)).all():
        checked += 1
        people = set(db.scalars(select(WorkSession.employee_id).where(WorkSession.job_id == job.id)).all())
        people |= set(db.scalars(select(WorkJobMember.employee_id).where(WorkJobMember.job_id == job.id)).all())
        first = _local_day(job.started_at) or _local_day(job.created_at) or _local_day(job.finished_at)
        last = _local_day(job.finished_at) or first
        first = min(first, last)
        refs = {r for r in (job.job_no, job.reference_no) if r}
        by_person = OperationLog.employee_id.in_(sorted(people) or [-1])
        if job.operation_type_id:
            by_person = by_person & (OperationLog.op_type_id == job.operation_type_id)
        found = db.scalar(select(func.count(OperationLog.id)).where(
            func.upper(OperationLog.warehouse_code) == (job.warehouse_code or "").upper(),
            OperationLog.work_date >= first, OperationLog.work_date <= last,
            OperationLog.status != "rejected", OperationLog.qty > 0, OperationLog.source != "work_job",
            or_(by_person, OperationLog.ref_no.in_(sorted(refs) or [""]))))
        if found:
            continue
        package = db.get(WorkPackage, job.work_package_id) if job.work_package_id else None
        row = {"job_id": job.id, "job_no": job.job_no, "title": job.title, "op_label": job.op_label,
               "warehouse_code": job.warehouse_code, "client": job.client, "reference_no": job.reference_no,
               "external_ref": job.external_ref, "package_no": package.package_no if package else None,
               "done_qty": float(job.done_qty or 0), "unit": job.unit or "", "crew": len(people),
               "started_on": first.isoformat() if first else None, "finished_on": last.isoformat() if last else None}
        if with_names:
            row["people"] = [f"{e.name}（{e.emp_no}）" for e in db.scalars(
                select(Employee).where(Employee.id.in_(sorted(people) or [-1])).order_by(Employee.name)).all()]
        rows.append(row)
    return {"rows": rows, "checked": checked, "date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
            "hint": "过渡期（3.1 执行事件上线之前）：Vorarbeiter 按波次在「作业记录」补录这些任务的拣货 / 打包件数"
                    "（作业单号填任务号，写明原因，留审计）。补录之后这条任务就不再出现在这里"}


# ── report 2: unmatched WMS actions in the HR ingest ─────────────────────────────────────────────────────────────────

def _wms_source_ids(db: Session) -> set[int]:
    from backend.models.operation import IngestSource
    from backend.models.wms_link import WmsInstance
    ids = {i for i in db.scalars(select(WmsInstance.ingest_source_id)).all() if i}
    ids |= set(db.scalars(select(IngestSource.id).where(func.lower(IngestSource.system) == "wms")).all())
    return ids


def unmatched_wms_actions(db: Session, date_from: date, date_to: date, *, codes: Optional[set[str]] = None) -> dict:
    """Records our WMS pushed that HR could not match (status unmatched), per warehouse × action × reason. Never per
    person: counts, quantities and the date range only."""
    from backend.models.operation import OperationLog
    sources = _wms_source_ids(db)
    stmt = select(OperationLog).where(
        OperationLog.status == "unmatched", OperationLog.work_date >= date_from, OperationLog.work_date <= date_to,
        _in_codes(OperationLog.warehouse_code, codes),
        or_(func.lower(OperationLog.source_system) == "wms", OperationLog.ingest_source_id.in_(sorted(sources) or [-1])))
    groups: dict[tuple, dict] = {}
    for log in db.scalars(stmt.order_by(OperationLog.work_date, OperationLog.id)).all():
        action = (log.op_label or log.op_code or "").strip() or "—"
        reason = "person" if log.employee_id is None else "operation"
        issue = (log.match_issue or "").strip()
        if reason == "person":
            issue = "员工未识别（按工号或操作员账号认不出人）"
        key = ((log.warehouse_code or "").upper(), action, reason, issue)
        g = groups.setdefault(key, {"warehouse_code": key[0], "action": action, "reason": reason,
                                    "reason_label": "认不出人" if reason == "person" else "认不出作业类型",
                                    "issue": issue, "records": 0, "qty": 0.0,
                                    "first_date": log.work_date.isoformat(), "last_date": log.work_date.isoformat()})
        g["records"] += 1
        g["qty"] += float(log.qty or 0)
        g["last_date"] = log.work_date.isoformat()
    rows = sorted(groups.values(), key=lambda g: (g["warehouse_code"], -g["records"], g["action"]))
    for g in rows:
        g["qty"] = round(g["qty"], 2)
    return {"rows": rows, "records": sum(g["records"] for g in rows), "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "hint": "认不出人：在「作业记录 › 操作员映射」把操作员账号映射到员工，再「重新匹配」；认不出作业类型：检查作业类型"
                    "（WMS 动作和代码的映射见计划 3.3；receipt 按生效日期映射到 RECV）。未匹配的记录不计工资、不进账单"}


# ── the 待归属 list: records without a package at a site with packages ────────────────────────────────────────────────

def _site_packages(db: Session, code: str, cache: dict) -> list:
    from backend.models.domain import WorkPackage
    key = (code or "").upper()
    if key not in cache:
        cache[key] = db.scalars(select(WorkPackage).where(func.upper(WorkPackage.warehouse_code) == key,
                                                          WorkPackage.status.in_(BILLED_PACKAGE_STATUSES))
                                .order_by(WorkPackage.package_no, WorkPackage.id)).all()
    return cache[key]


def _covers(package, day: date) -> bool:
    return package.effective_from <= day and (package.effective_until is None or package.effective_until >= day)


def placement_on(db: Session, employee_id: Optional[int], package_id: int, day: date):
    from backend.models.domain import WorkAssignment
    if not employee_id:
        return None
    return db.scalar(select(WorkAssignment).where(
        WorkAssignment.employee_id == employee_id, WorkAssignment.work_package_id == package_id,
        WorkAssignment.status.in_(PLACEMENT_STATES), WorkAssignment.effective_from <= day,
        or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= day))
        .order_by(WorkAssignment.id.desc()))


def _container_workers(cn) -> list[int]:
    try:
        return [int(v) for v in json.loads(cn.worker_ids or "[]") if str(v).isdigit()]
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _candidates(db: Session, packages: list, day: date, people: list[int], names: dict) -> list[dict]:
    from backend.models.domain import CustomerContract
    from backend.models.finance import Customer
    out = []
    for p in packages:
        if not _covers(p, day):
            continue
        contract = db.get(CustomerContract, p.customer_contract_id)
        customer = db.get(Customer, p.customer_id)
        unplaced = [names.get(e, f"#{e}") for e in people if placement_on(db, e, p.id, day) is None]
        out.append({"work_package_id": p.id, "package_no": p.package_no, "name": p.name,
                    "customer": customer.name if customer else None,
                    "delivery_model": (contract.delivery_model if contract else None) or p.delivery_model,
                    "model_label": MODEL_LABELS.get((contract.delivery_model if contract else None) or p.delivery_model, ""),
                    "placed": bool(people) and not unplaced, "unplaced": unplaced})
    return out


def unassigned_records(db: Session, date_from: date, date_to: date, *, codes: Optional[set[str]] = None,
                       limit: int = 500) -> dict:
    """What the invoice draft leaves out as 'unlinked' (finance.InvoicePrices.resolve): billable timesheets
    (fin_pending / booked, not container shares), approved container records and confirmed operation logs (not
    container shares, not pay-only) without a work package, at a site where a package is valid on the work date."""
    from backend.models.container import ContainerRecord
    from backend.models.employee import Employee
    from backend.models.operation import OperationLog, OperationType
    from backend.models.timesheet import Timesheet
    cache: dict = {}
    rows: list[dict] = []
    names: dict[int, str] = {}

    def name_of(employee_id) -> str:
        if employee_id and employee_id not in names:
            e = db.get(Employee, employee_id)
            names[employee_id] = f"{e.name}（{e.emp_no}）" if e else f"#{employee_id}"
        return names.get(employee_id, "") if employee_id else ""

    def add(kind: str, rec, ref: str, people: list[int], amount: str, extra: Optional[dict] = None) -> None:
        packages = [p for p in _site_packages(db, rec.warehouse_code, cache) if _covers(p, rec.work_date)]
        if not packages:
            return     # no package that day: the old price source still bills it (5.4 removes that), nothing to assign
        for e in people:
            name_of(e)
        rows.append({"kind": kind, "kind_label": KIND_LABELS[kind], "id": rec.id, "ref": ref,
                     "work_date": rec.work_date.isoformat(), "warehouse_code": rec.warehouse_code,
                     "people": [names.get(e, f"#{e}") for e in people], "amount": amount,
                     "candidates": _candidates(db, packages, rec.work_date, people, names), **(extra or {})})

    for t in db.scalars(select(Timesheet).where(
            Timesheet.work_package_id.is_(None), Timesheet.work_date >= date_from, Timesheet.work_date <= date_to,
            Timesheet.approval_status.in_(["fin_pending", "booked"]), Timesheet.settlement_type != "container",
            _in_codes(Timesheet.warehouse_code, codes)).order_by(Timesheet.work_date, Timesheet.id)).all():
        add("timesheet", t, t.ts_no, [t.employee_id] if t.employee_id else [], f"{float(t.hours or 0):g} 小时")
    for c in db.scalars(select(ContainerRecord).where(
            ContainerRecord.work_package_id.is_(None), ContainerRecord.work_date >= date_from,
            ContainerRecord.work_date <= date_to, ContainerRecord.approval_status.in_(["wh_approved", "fin_approved"]),
            _in_codes(ContainerRecord.warehouse_code, codes)).order_by(ContainerRecord.work_date, ContainerRecord.id)).all():
        add("container", c, f"{c.cn_no} · {c.container_no}", _container_workers(c), f"{c.container_type} {'装柜' if c.load_type == 'load' else '卸柜'}")
    types = {t.id: t for t in db.scalars(select(OperationType)).all()}
    for log in db.scalars(select(OperationLog).where(
            OperationLog.work_package_id.is_(None), OperationLog.work_date >= date_from, OperationLog.work_date <= date_to,
            OperationLog.status == "confirmed", OperationLog.source != "container", OperationLog.op_type_id.isnot(None),
            # pay-only rows (receipt → RECV, lane INGEST) are never billed, so there is nothing to assign
            *([OperationLog.pay_only.isnot(True)] if hasattr(OperationLog, "pay_only") else []),
            _in_codes(OperationLog.warehouse_code, codes))
            .order_by(OperationLog.work_date, OperationLog.id)).all():
        t = types.get(log.op_type_id)
        amount = f"{float(log.qty or 0):g} {t.unit if t else ''}".strip() + (f" · {float(log.hours):g} 小时" if log.hours else "")
        extra = {"op_code": t.code if t else log.op_code}
        if log.source == "work_job":
            extra["via_job"] = True    # linked through the job (现场派工 › 更正), not here
        add("operation", log, log.op_no + (f" · {log.ref_no}" if log.ref_no else ""),
            [log.employee_id] if log.employee_id else [], amount, extra)
        if len(rows) >= limit:
            break
    return {"rows": rows[:limit], "count": len(rows[:limit]), "date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
            "hint": "这些记录没挂工作包，账单不再自动算到甲方在这个仓的工作包上，也就没有计入账单草稿。逐条归到正确的工作包"
                    "（只能选作业日生效、记录上的人当天派驻在上面的工作包）后重新生成草稿。现场任务的作业记录在「现场派工 › 更正」"
                    "给任务挂工作包"}


def assign_record(db: Session, user, kind: str, record_id: int, package_id: int, reason: str) -> dict:
    """Link one unlinked record to a work package by hand (audit log, new verification revision). Raises GapError."""
    from backend.models.audit_log import AuditLog
    from backend.models.container import ContainerRecord
    from backend.models.domain import WorkPackage
    from backend.models.operation import OperationLog
    from backend.models.timesheet import Timesheet
    from backend.services.access import effective_warehouse_codes
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise GapError(422, "请写明归属依据（至少 3 个字），会留审计")
    model = {"timesheet": Timesheet, "container": ContainerRecord, "operation": OperationLog}.get(kind)
    if model is None:
        raise GapError(400, "只能归属工时、柜记录或作业记录")
    rec = db.scalar(select(model).where(model.id == record_id).with_for_update())
    codes = effective_warehouse_codes(db, user)
    if rec is None or (codes is not None and (rec.warehouse_code or "").upper() not in codes):
        raise GapError(404, f"{KIND_LABELS[kind]}不存在")
    if rec.work_package_id:
        current = db.get(WorkPackage, rec.work_package_id)
        raise GapError(409, f"这条{KIND_LABELS[kind]}已经挂在工作包 {current.package_no if current else rec.work_package_id} 上，"
                            "不在待归属清单里（改挂请走对应记录的更正）")
    if kind == "operation" and rec.source == "work_job":
        raise GapError(409, "这是现场任务的作业记录：请在「现场派工 › 更正」给任务挂工作包，会重建这个任务所有人的作业记录")
    if kind == "operation" and rec.source == "container":
        raise GapError(409, "这是柜记录的分摊行：请归属对应的柜记录")
    package = db.get(WorkPackage, package_id)
    if package is None or (package.warehouse_code or "").upper() != (rec.warehouse_code or "").upper():
        raise GapError(400, "工作包不存在或不在这条记录的仓库")
    if package.status not in BILLED_PACKAGE_STATUSES or not _covers(package, rec.work_date):
        raise GapError(409, f"工作包 {package.package_no} 在作业日 {rec.work_date:%d.%m.%Y} 不生效（或还是草稿 / 已取消），不能归到它上面")
    people = _container_workers(rec) if kind == "container" else ([rec.employee_id] if rec.employee_id else [])
    if not people:
        raise GapError(409, "这条记录没有认出的人，归属不了：先在「作业记录」把人认出来")
    from backend.models.employee import Employee
    placements = {}
    for e in people:
        placed = placement_on(db, e, package.id, rec.work_date)
        if placed is None:
            who = db.get(Employee, e)
            raise GapError(409, f"{who.name if who else f'#{e}'} 在 {rec.work_date:%d.%m.%Y} 没有派驻到工作包 {package.package_no}："
                                "只能归到当天派驻的工作包（派遣和承揽不混用）。先在「驻场编制」补驻场（派遣现场先发点名书），再归属")
        placements[e] = placed
    rec.work_package_id = package.id
    revised = 0
    if kind == "timesheet":
        from backend.models.verification import VerificationCase
        from backend.services.verification_cases import ensure_timesheet_verification_cases
        rec.work_assignment_id = placements[people[0]].id     # the pair (package, placement) always matches
        db.flush()
        if db.scalar(select(VerificationCase.id).where(VerificationCase.reference_type == "timesheet",
                                                       VerificationCase.reference_id == rec.id).limit(1)):
            revised += ensure_timesheet_verification_cases(db, rec, created_by=user.id)
    else:
        from backend.services.ops_ingest import ensure_operation_verification_cases
        logs = [rec] if kind == "operation" else db.scalars(select(OperationLog).where(
            OperationLog.source == "container", OperationLog.external_ref.in_(
                [f"container:{rec.cn_no}:{e}" for e in people]))).all()
        for log in logs:
            if log is rec or log.work_package_id is None:
                log.work_package_id = package.id
                placed = placements.get(log.employee_id)
                if placed is not None:
                    log.work_assignment_id = placed.id
        db.flush()
        for log in logs:
            revised += ensure_operation_verification_cases(db, log, created_by=user.id)
    ref = getattr(rec, "ts_no", None) or getattr(rec, "cn_no", None) or getattr(rec, "op_no", None)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="unlinked_record_assigned",
                    target_table=model.__tablename__, target_id=str(rec.id),
                    detail=f"待归属 {KIND_LABELS[kind]} {ref}（{rec.work_date:%Y-%m-%d} {rec.warehouse_code}）→ 工作包 "
                           f"{package.package_no}；核验新版本 {revised} 条。依据：{reason}"))
    db.flush()
    return {"ok": True, "kind": kind, "id": rec.id, "work_package_id": package.id, "package_no": package.package_no,
            "verification_revisions": revised}


def codes_for(db: Session, user) -> Optional[set[str]]:
    from backend.services.access import effective_warehouse_codes
    return effective_warehouse_codes(db, user)


def default_window(date_from: Optional[date], date_to: Optional[date], days: int = 31) -> tuple[date, date]:
    from backend.services.access import business_date
    end = date_to or business_date()
    start = date_from or (end - timedelta(days=days - 1))
    if start > end:
        raise GapError(400, "开始日期晚于结束日期")
    if (end - start).days > 366:
        raise GapError(400, "一次最多查 366 天")
    return start, end
