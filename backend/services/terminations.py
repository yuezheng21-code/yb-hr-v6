"""
Apply terminations whose last working day has passed.

A termination approved with a future last day keeps the employee active and the contract running
until that day (notice period), the last day included. This job — run at startup and hourly — then, once the
last day is over (00:00 after it, or the clock-out of a shift started that day if later; see end_employment),
marks the employee inactive, ends the contracts, the login (unless kept for self-service at approval time), every
WMS session, the badge, the placements and the operator aliases in one go.
The same loop applies salary changes that were approved with a future effective date, switches the pay
model of contracts signed before they start (training contract → allowance, Übernahme → hourly) on the start
date (§ 17 Abs. 1, § 18 Abs. 1 BBiG), switches the employee's employer company to the employer of the contract that
starts today (a new employment relationship with a sister GmbH), anchors
the working-time journal once a day and issues last month's working-time statements.
"""
from __future__ import annotations
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo
from sqlalchemy import select
from backend.services.access import business_date

_STARTED = False


# ── end of employment: one moment, everything at once (实施总计划 0.5, K4) ───────────────────────────────────────────
# The last day (leave_date) is an ordinary working day: login, badge, WMS, placements all stay. The access ends at the
# later of 00:00 (Europe/Berlin) after the last day and the end of a shift started on or before the last day — before
# shift objects exist (plan 1.1): an open clock-in (the person's last clock event is a clock-in of the last day or
# earlier) waits for its clock-out, at most until its start + SHIFT_CLOSE_MAX_HOURS. Then one job ends, in one go: the
# HR login, every WMS session (revoke_everywhere; synchronously in the hourly job, in the background after the commit
# when an approval of a past last day ends it at once; a WMS that does not confirm leaves a reminder for HR; a revoke
# lost in a restart is re-run by the hourly job from its pending marker, R-P5),
# the badge (code cleared, time of voiding kept), the planned / active placements (end = last day) and the operator
# aliases (valid until the last day). Known limit until plan 3.9: the WMS gate checks the calendar day, so a WMS task
# after 00:00 of a night shift on the last day is refused there; the HR clock-out works.
SHIFT_CLOSE_MAX_HOURS = 16
BERLIN = ZoneInfo("Europe/Berlin")


def open_last_shift(db, emp, now: datetime):
    """(clock-in, latest close) of a shift that holds the revocation back, or None: the person's last clock event is a
    clock-in on or before the last day without a clock-out, and its start + SHIFT_CLOSE_MAX_HOURS is still ahead."""
    from backend.models.clock import ClockEvent

    from backend.services import shifts

    last = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == emp.id)
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))
    # 1.1: a shift on a break is still open (the revocation waits for its clock-out too)
    if last is None or not (last.clock_type == "in" or shifts.is_break(last)) or (emp.leave_date and last.work_date > emp.leave_date):
        return None
    start = shifts.started_at(db, last)   # the shift's own start, in UTC
    if start is None:
        return None
    started = start.replace(tzinfo=timezone.utc).astimezone(BERLIN)
    latest = started + timedelta(hours=SHIFT_CLOSE_MAX_HOURS)
    return (last, latest) if now.astimezone(BERLIN) < latest else None


def termination_due(db, emp, now: Optional[datetime] = None) -> bool:
    """K4: the last day is over (leave_date before today, Europe/Berlin) and no shift of the last day is still open."""
    now = now or datetime.now(BERLIN)
    if emp.leave_date is None or emp.leave_date >= now.astimezone(BERLIN).date():
        return False
    return open_last_shift(db, emp, now) is None


PENDING_REVOKES_KEY = "termination_pending_wms_revokes"   # Session.info: revokes waiting for the caller's commit
# R-P5: every WMS revoke of an ended employment leaves an AuditLog marker in the same transaction as the HR change
# (REVOKE_PENDING, target users/<user id>), and a REVOKE_DONE row (target audit_logs/<marker id>) once the revoke ran —
# in the background thread or synchronously in the hourly job. A marker without its done row older than
# REVOKE_RETRY_AFTER (the process restarted before the thread finished, the thread failed) is re-run by the hourly job
# (retry_pending_wms_revokes), until plan 2.8's outbox replaces this.
REVOKE_PENDING = "termination_wms_revoke_pending"
REVOKE_DONE = "termination_wms_revoke_done"
REVOKE_RETRY_AFTER = timedelta(minutes=5)
REVOKE_RETRY_WINDOW = timedelta(days=30)   # older markers are left alone (their WMS sessions expired long ago)


def _revoke_pending_marker(db, user_id: int, emp, actor: str) -> int:
    """Write the pending marker (not committed: it goes with the caller's commit of the termination) → its id."""
    from backend.models.audit_log import AuditLog

    marker = AuditLog(username="system", user_display=actor, action=REVOKE_PENDING, target_table="users",
                      target_id=str(user_id),
                      detail=json.dumps({"employee_id": emp.id, "name": emp.name, "emp_no": emp.emp_no,
                                         "leave": emp.leave_date.isoformat() if emp.leave_date else None},
                                        ensure_ascii=False))
    db.add(marker)
    db.flush()
    return marker.id


def _revoke_done(db, marker_id: Optional[int], failed: list[str], note: str = "") -> None:
    if not marker_id:
        return
    from backend.models.audit_log import AuditLog

    db.add(AuditLog(username="system", user_display="离职收回", action=REVOKE_DONE, target_table="audit_logs",
                    target_id=str(marker_id),
                    detail=(note + ("WMS 没有确认撤销：" + "、".join(failed) + "（已提醒 HR）" if failed else "WMS 撤销已确认"))[:500]))


def _wms_unconfirmed_reminder(db, name: str, emp_no: str, leave, failed: list[str]) -> None:
    body = (f"{name}（{emp_no}）最后一天 {leave.isoformat()}，HR 已收回权限，但以下 WMS 没有确认撤销："
            f"{'、'.join(failed)}。已打开的 WMS 会话可能还能用（最长 10 小时）：请在这些 WMS 里手工停用这个账号，"
            f"或等 WMS 恢复连接后在「系统 › 用户」里对这个账号再执行一次停用。")
    from backend.models.message import SystemMessage
    for role in ("hr", "admin"):
        db.add(SystemMessage(sender="system", sender_display="离职收回", recipient_role=role,
                             subject=f"WMS 撤销未确认：{name}（{emp_no}）"[:200], body=body,
                             msg_type="alert", priority="high"))


def _revoke_in_background(bind, user_id: int, name: str, emp_no: str, leave, marker_id: Optional[int] = None) -> None:
    """Thread body: revoke at every WMS (each waits at most 10 s), then the reminder for the ones that did not confirm,
    and the done row for the pending marker, in a session of its own (the request's session is closed by then). If the
    thread dies first, the marker stays pending and the hourly job runs the revoke again (R-P5)."""
    from sqlalchemy.orm import sessionmaker
    from backend.services.wms_sso import revoke_everywhere

    db = sessionmaker(bind=bind)()
    try:
        failed = revoke_everywhere(db, user_id, wait=True)
        if failed:
            _wms_unconfirmed_reminder(db, name, emp_no, leave, failed)
        _revoke_done(db, marker_id, failed)
        db.commit()
    except Exception as exc:  # noqa: BLE001 — never let a background revoke crash anything; the hourly job retries
        db.rollback()
        print(f"⚠ background WMS revoke for user {user_id} failed: {type(exc).__name__}: {exc}")
    finally:
        db.close()


def start_pending_wms_revokes(db) -> list[threading.Thread]:
    """Run right after the commit that ended the employments (people-10): the WMS revokes end_employment(revoke_wms=
    "after_commit") recorded, each in a background thread — the HTTP request does not wait N × 10 s for unreachable WMS,
    and a WMS is only told after HR's own change is committed. Returns the started threads (tests join them)."""
    pending = db.info.pop(PENDING_REVOKES_KEY, None) or []
    threads = []
    bind = db.get_bind()
    for user_id, name, emp_no, leave, marker_id in pending:
        t = threading.Thread(target=_revoke_in_background, args=(bind, user_id, name, emp_no, leave, marker_id),
                             name=f"yb-termination-revoke-{user_id}", daemon=True)
        t.start()
        threads.append(t)
    return threads


def end_employment(db, emp, *, now: Optional[datetime] = None, deactivate_login: Optional[bool] = None,
                   actor: str = "系统任务", commit: bool = True, revoke_wms: str = "wait") -> dict:
    """Everything that ends with the employment, in one go (call only when termination_due). DB changes first (with
    commit: committed), then the WMS revoke; the WMS that did not confirm get a reminder to HR.
    ``revoke_wms``: "wait" (the hourly job) revokes synchronously here; "after_commit" (the approval request, which
    commits itself) only records the revoke — the caller runs start_pending_wms_revokes(db) after its commit, and the
    revoke runs in the background (people-10).
    ``deactivate_login`` None = as decided at approval (the latest termination event, default True); False keeps the
    account for the leaver's self-service (payslips) — the WMS sessions end either way. Returns what was done."""
    from backend.models.audit_log import AuditLog
    from backend.models.operation import OperatorAlias
    from backend.models.personnel import EmployeeContract, EmployeeEvent
    from backend.models.user import User
    from backend.routers.staffing import end_placements_at_leave

    now = now or datetime.now(BERLIN)
    leave = emp.leave_date
    emp.status = "inactive"
    for contract in db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == emp.id,
                                                              EmployeeContract.status == "active")):
        contract.status = "ended"
        if not contract.end_date or contract.end_date > leave:
            contract.end_date = leave
    linked = db.get(User, emp.user_id) if emp.user_id else None
    if linked is not None:
        if deactivate_login is None:
            event = db.scalar(select(EmployeeEvent).where(EmployeeEvent.employee_id == emp.id,
                                                          EmployeeEvent.event_type == "termination")
                              .order_by(EmployeeEvent.id.desc()))
            details = json.loads(event.details) if event and event.details else {}
            deactivate_login = details.get("deactivate_login", True)
        linked.account_category = "terminated"
        if deactivate_login:
            linked.is_active = False
    badge_voided = bool(emp.badge_code)
    if badge_voided:
        emp.badge_code = None
        emp.badge_voided_at = now.astimezone(timezone.utc).replace(tzinfo=None)
    placements = end_placements_at_leave(db, emp.id, leave, actor)
    from backend.services.onboarding_docs import close_when_gone
    close_when_gone(db, emp, actor)   # 入职材料: an open collection ends with the employment, not an hour later
    aliases = 0
    for alias in db.scalars(select(OperatorAlias).where(OperatorAlias.employee_id == emp.id)).all():
        if alias.valid_until is None or alias.valid_until > leave:
            alias.valid_until = leave
            aliases += 1
    db.add(AuditLog(username="system", user_display=actor, action="termination_executed", target_table="employees",
                    target_id=str(emp.id),
                    detail=f"{emp.emp_no} {emp.name}：最后一天 {leave.isoformat()}，{now.astimezone(BERLIN):%Y-%m-%d %H:%M} 收回："
                           f"HR 登录{'停用' if linked is not None and deactivate_login else ('保留自助' if linked is not None else '无账号')}、"
                           f"工牌{'作废' if badge_voided else '无'}、驻场 {len(placements)} 段结束、别名 {aliases} 个到期、WMS 会话撤销"))
    # R-P5: the pending marker goes into the same commit as the HR change, so a restart between that commit and the
    # end of the WMS revoke leaves a marker for the hourly retry instead of nothing
    marker_id = _revoke_pending_marker(db, linked.id, emp, actor) if linked is not None else None
    if commit:
        db.commit()
    failed: list[str] = []
    if linked is not None and revoke_wms == "after_commit":
        db.info.setdefault(PENDING_REVOKES_KEY, []).append((linked.id, emp.name, emp.emp_no, leave, marker_id))
    elif linked is not None:
        from backend.services.wms_sso import revoke_everywhere
        failed = revoke_everywhere(db, linked.id, wait=True)
        if failed:
            _wms_unconfirmed_reminder(db, emp.name, emp.emp_no, leave, failed)
        _revoke_done(db, marker_id, failed)
        if commit:
            db.commit()
    return {"employee_id": emp.id, "placements": placements, "aliases": aliases, "badge_voided": badge_voided,
            "login_deactivated": bool(linked is not None and deactivate_login), "wms_unconfirmed": failed}


def close_leftovers_of_ended_employments(db) -> int:
    """Hourly job, idempotent: employments ended before 0.5 (or set inactive another way) only lost the HR login — the
    badge, the placements and the aliases stayed (H01: the AÜG 18-month count kept running, a re-hire revived the old
    card). For every inactive person with a last day in the past: void a remaining badge, end the planned / active
    placements on the last day, end the aliases. No WMS call (their WMS sessions expired long ago; the roster drops
    inactive people). Returns the number of people changed."""
    from backend.models.audit_log import AuditLog
    from backend.models.domain import WorkAssignment
    from backend.models.employee import Employee
    from backend.models.operation import OperatorAlias
    from backend.routers.staffing import end_placements_at_leave
    from sqlalchemy import or_

    today = business_date()
    open_placement = select(WorkAssignment.id).where(
        WorkAssignment.employee_id == Employee.id, WorkAssignment.status.in_(("planned", "active")),
        or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until > Employee.leave_date)).exists()
    open_alias = select(OperatorAlias.id).where(
        OperatorAlias.employee_id == Employee.id,
        or_(OperatorAlias.valid_until.is_(None), OperatorAlias.valid_until > Employee.leave_date)).exists()
    rows = db.scalars(select(Employee).where(
        Employee.status == "inactive", Employee.leave_date.is_not(None), Employee.leave_date < today,
        or_(Employee.badge_code.is_not(None), open_placement, open_alias)).order_by(Employee.id)).all()
    for emp in rows:
        voided = bool(emp.badge_code)
        if voided:
            emp.badge_code = None
            emp.badge_voided_at = datetime.utcnow()
        placements = end_placements_at_leave(db, emp.id, emp.leave_date, "系统任务（离职收尾补做）")
        aliases = 0
        for alias in db.scalars(select(OperatorAlias).where(OperatorAlias.employee_id == emp.id)).all():
            if alias.valid_until is None or alias.valid_until > emp.leave_date:
                alias.valid_until = emp.leave_date
                aliases += 1
        db.add(AuditLog(username="system", user_display="系统任务", action="termination_leftovers_closed",
                        target_table="employees", target_id=str(emp.id),
                        detail=f"{emp.emp_no} {emp.name}：已离职（最后一天 {emp.leave_date.isoformat()}），补做收尾："
                               f"工牌{'作废' if voided else '无'}、驻场 {len(placements)} 段结束、别名 {aliases} 个到期"))
    if rows:
        db.commit()
    return len(rows)


def retry_pending_wms_revokes(db, now: Optional[datetime] = None) -> int:
    """Hourly job (R-P5): the WMS revoke of an ended employment whose pending marker has no done row after
    REVOKE_RETRY_AFTER (the background thread was lost in a restart, or failed) runs again here, synchronously; the WMS
    that do not confirm get the 「WMS 撤销未确认」 reminder, and the marker is closed either way (no reminder every hour).
    A person active again by now (re-hired) is skipped: their new sessions are not revoked. Returns the markers handled."""
    from backend.models.audit_log import AuditLog
    from backend.models.employee import Employee
    from backend.services.wms_sso import revoke_everywhere

    utc_now = (now.astimezone(timezone.utc).replace(tzinfo=None) if now else datetime.utcnow())
    markers = db.scalars(select(AuditLog).where(
        AuditLog.action == REVOKE_PENDING, AuditLog.created_at <= utc_now - REVOKE_RETRY_AFTER,
        AuditLog.created_at >= utc_now - REVOKE_RETRY_WINDOW).order_by(AuditLog.id)).all()
    if not markers:
        return 0
    done = set(db.scalars(select(AuditLog.target_id).where(
        AuditLog.action == REVOKE_DONE, AuditLog.target_id.in_([str(m.id) for m in markers]))).all())
    handled = 0
    for marker in markers:
        if str(marker.id) in done:
            continue
        try:
            info = json.loads(marker.detail or "{}")
        except (TypeError, ValueError):
            info = {}
        try:
            user_id = int(marker.target_id)
            emp = db.get(Employee, info.get("employee_id")) if info.get("employee_id") else None
            if emp is not None and emp.status == "active":
                _revoke_done(db, marker.id, [], "补做跳过：此人已重新在职，")
            else:
                failed = revoke_everywhere(db, user_id, wait=True)
                if failed:
                    from datetime import date as _date
                    leave = _date.fromisoformat(info["leave"]) if info.get("leave") else business_date()
                    _wms_unconfirmed_reminder(db, info.get("name") or "", info.get("emp_no") or "", leave, failed)
                _revoke_done(db, marker.id, failed, "每小时任务补做：")
            db.commit()
            handled += 1
        except Exception as exc:  # noqa: BLE001 — one marker must not stop the others; the next run retries it
            db.rollback()
            print(f"⚠ retry of WMS revoke marker {marker.id} failed: {type(exc).__name__}: {exc}")
    return handled


def apply_due_terminations(db, now: Optional[datetime] = None) -> int:
    """Hourly job: end every employment whose last day is over (termination_due). One person at a time, so one
    failure does not hold back the others."""
    from backend.models.employee import Employee

    if now is None:
        today, now = business_date(), datetime.now(BERLIN)
    else:
        today = now.astimezone(BERLIN).date()
    changed = 0
    for emp in db.scalars(select(Employee).where(Employee.status == "active", Employee.leave_date.is_not(None),
                                                 Employee.leave_date < today)).all():
        if not termination_due(db, emp, now):
            continue   # a shift of the last day is still open: wait for its clock-out (at most start + 16 h)
        try:
            end_employment(db, emp, now=now)
            changed += 1
        except Exception as exc:  # noqa: BLE001 — logged; the next run retries this person
            db.rollback()
            print(f"⚠ termination of employee {emp.id} failed: {type(exc).__name__}: {exc}")
    return changed


def purge_clock_locations(db) -> int:
    """Data minimisation: drop booking coordinates after ``clock_location_retention_days``;
    the booking itself (time, warehouse) is kept for the statutory retention period."""
    from datetime import timedelta
    from backend.models.clock import ClockEvent
    from backend.services import settings_store

    days = int(settings_store.get("clock_location_retention_days") or 0)
    if days <= 0:
        return 0
    cutoff = business_date() - timedelta(days=days)
    rows = db.scalars(select(ClockEvent).where(ClockEvent.work_date < cutoff,
                                               ClockEvent.latitude.is_not(None)).limit(5000)).all()
    for row in rows:
        row.latitude = row.longitude = row.accuracy_m = None
    if rows:
        db.commit()
    return len(rows)


def _run_due_jobs(db) -> None:
    from backend.routers.personnel import apply_due_contract_pay, apply_due_employers, apply_due_salary_changes
    from backend.routers.staff_changes import apply_due_staff_changes
    from backend.services.time_anchor import anchor_if_due
    from backend.services.clock_corrections import hourly as correction_hourly
    from backend.services.clock_drafts import draft_due_from_clock
    from backend.services.time_statements import generate_due_statements
    from backend.routers.referrals import remind_due_milestones
    from backend.services.wage_policy import remind_due as remind_wage_policy
    from backend.services.short_term import remind_due as remind_short_term
    from backend.services.compliance_hub import remind_due as remind_compliance
    from backend.services.sla_report import monthly_notice as sla_monthly_notice
    from backend.services.wms_sso import revoke_ended_placements
    from backend.routers.clock import escalate_missing_clock_out_tasks

    jobs = (("termination(s)", apply_due_terminations),
            ("ended employment(s): badge / placements / aliases closed", close_leftovers_of_ended_employments),
            ("WMS revoke(s) of ended employments retried", retry_pending_wms_revokes),
            ("contract pay switch(es)", apply_due_contract_pay),
            ("employer switch(es)", apply_due_employers),
            ("salary change(s)", apply_due_salary_changes),
            ("staff change(s)", apply_due_staff_changes),
            ("clock correction follow-up(s)", correction_hourly),
            ("timesheet draft(s) from clock", draft_due_from_clock),
            ("journal anchor", anchor_if_due), ("working-time statement(s)", generate_due_statements),
            ("clock location(s) purged", purge_clock_locations),
            ("missing clock-out task(s) escalated to HR", escalate_missing_clock_out_tasks),
            ("referral milestone(s) waiting", remind_due_milestones),
            ("wage policy reminder(s)", remind_wage_policy),
            ("short-term limit reminder(s)", remind_short_term),
            ("compliance reminder(s)", remind_compliance),
            ("SLA report notice(s)", sla_monthly_notice),
            ("missing-hours reminder(s) before the payroll cutoff", lambda db: __import__("backend.services.pay_gate", fromlist=["pay_gate"]).remind_missing_hours(db)),
            ("client-WMS access re-checked after placement end(s)", revoke_ended_placements),
            ("assignment notice(s) sent", lambda db: __import__("backend.services.assignment_notice", fromlist=["assignment_notice"]).send_due(db)),
            ("onboarding document follow-up(s)", lambda db: __import__("backend.services.onboarding_docs", fromlist=["onboarding_docs"]).follow_up(db)))
    from backend.services import agents
    for label, job in jobs:
        try:  # one failing job must not stop the others
            n = job(db)
            agents.record_job(label, None)
            if n:
                print(f"   HR job: {label} → {n}")
        except Exception as exc:
            db.rollback()
            agents.record_job(label, f"{type(exc).__name__}: {exc}"[:300])   # the system agent reports it
            print(f"⚠ HR job {label} failed: {type(exc).__name__}: {exc}")
    # F-48: the agents' round, last, so that the system agent sees how the jobs above went
    try:
        summary = agents.run(db, job_failures=agents.job_results())
        if summary["new"] or summary["resolved"] or summary["escalated"]:
            print(f"   agents: {summary['new']} new, {summary['resolved']} closed, {summary['escalated']} up, {summary['messages']} message(s)")
    except Exception as exc:
        db.rollback()
        print(f"⚠ agents round failed: {type(exc).__name__}: {exc}")


_HR_JOB_LOCK_ID = 497782012


def _loop(stop_event: threading.Event | None = None) -> None:
    from backend.database import SessionLocal
    from backend.services.pg_lock import try_advisory_lock
    stop = stop_event or threading.Event()
    while not stop.is_set():
        try:
            with try_advisory_lock(_HR_JOB_LOCK_ID) as acquired:
                if acquired:
                    with SessionLocal() as db:
                        _run_due_jobs(db)
        except Exception as exc:  # never kill the process over a housekeeping job
            print(f"⚠ HR job loop failed: {type(exc).__name__}: {exc}")
        stop.wait(3600)


def start_termination_job(stop_event: threading.Event | None = None) -> threading.Event:
    global _STARTED
    stop = stop_event or threading.Event()
    if _STARTED:
        return stop
    _STARTED = True
    threading.Thread(target=_loop, args=(stop,), name="yb-terminations", daemon=True).start()
    return stop
