"""替岗 (owner, 2026-11-18: 「我们需要更多的临时工来替岗」): a site asks for people for some hours; the system offers the
shift to our own staff who may take it and said they want to; whoever accepts first has it.

Who is offered a shift (eligibility): an active own employee of the site tier who belongs to the site that day, is in the
pool (Employee.relief_available: the person's own word — the shift is voluntary, § 12 TzBfG), has a login to answer
with, and for whom the shift is lawful and possible:
- not on leave, not at work now, no other accepted shift in the same hours;
- 11 h rest since the last clock-out of an earlier day (§ 5 ArbZG); on the same day the hours already worked plus the
  shift stay within the daily limit (§ 3 ArbZG);
- within 60 h in the week, and the 24-week average stays within 8 h a working day (§ 3 ArbZG);
- short-term employment days left, pre-start papers done, placed on the work package if one is named (and no AÜG
  placement that day for work without a package), qualified for the operation type if one is named.
Everyone else of the site is listed with the reason, so the site lead sees why somebody was not asked.

The request, the offers and every answer are stored; the punches of the shift are ordinary punches. Suppliers are not
part of this step."""
from __future__ import annotations

import secrets
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.relief import ReliefOffer, ReliefRequest
from backend.models.user import User
from backend.services import shift_limits, shifts

AVERAGE_WEEKS = 24
AVERAGE_DAY_HOURS = 8.0
WEEK_HOURS = 60.0
ARRIVAL_EARLY = timedelta(hours=2)
NO_SHOW_AFTER = timedelta(minutes=15)

# the worker reads offers and notices in the language of the account (others: English)
_TEXT = {
    "offer": {
        "zh": ("临时班：{site} {day} {start}–{end}", "{site} 需要 {n} 个人，{day} {start}–{end}。愿意来就在手机「我的作业」里点「接这个班」，先到先得。自愿：不接没有任何影响。"),
        "de": ("Zusatzschicht: {site} {day} {start}–{end}", "{site} braucht {n} Personen, {day} {start}–{end}. Wer kommen möchte, tippt in der App unter „Meine Aufgaben“ auf „Annehmen“ – wer zuerst zusagt, bekommt die Schicht. Freiwillig: Ablehnen hat keine Folgen."),
        "en": ("Extra shift: {site} {day} {start}–{end}", "{site} needs {n} people, {day} {start}–{end}. If you want to come, tap “Accept” under “My jobs” in the app – first come, first served. Voluntary: saying no has no consequences."),
        "ar": ("وردية إضافية: {site} {day} {start}–{end}", "يحتاج {site} إلى {n} أشخاص، {day} {start}–{end}. إذا أردت الحضور اضغط «قبول» في «مهامي» في التطبيق – الأولوية لمن يقبل أولاً. اختياري: الرفض لا يترتب عليه شيء."),
    },
    "cancelled": {
        "zh": ("临时班取消：{site} {day} {start}–{end}", "{site} {day} {start}–{end} 的临时班取消了，不用来了。"),
        "de": ("Zusatzschicht abgesagt: {site} {day} {start}–{end}", "Die Zusatzschicht {site} {day} {start}–{end} ist abgesagt, du musst nicht kommen."),
        "en": ("Extra shift cancelled: {site} {day} {start}–{end}", "The extra shift at {site} on {day} {start}–{end} is cancelled. You do not need to come."),
        "ar": ("أُلغيت الوردية الإضافية: {site} {day} {start}–{end}", "أُلغيت الوردية الإضافية في {site} يوم {day} {start}–{end}. لا حاجة للحضور."),
    },
}


def utcnow() -> datetime:
    return datetime.utcnow()


def to_utc(day: date, hhmm: str) -> datetime:
    hour, minute = (int(x) for x in hhmm.split(":"))
    return shifts.to_utc(datetime.combine(day, time(hour, minute)))


def window(day: date, start: str, end: str) -> tuple[datetime, datetime]:
    """UTC start and end of a shift given in site time; an end at or before the start is the next day."""
    begin, finish = to_utc(day, start), to_utc(day, end)
    if finish <= begin:
        finish = to_utc(day + timedelta(days=1), end)
    return begin, finish


def local(moment: datetime) -> datetime:
    return moment.replace(tzinfo=timezone.utc).astimezone(shifts.TZ)


def hours_of(request) -> float:
    return (request.end_at - request.start_at).total_seconds() / 3600


def _texts(request, lang: Optional[str], kind: str) -> tuple[str, str]:
    subject, body = _TEXT[kind].get(lang or "zh") or _TEXT[kind]["en"]
    values = {"site": request.warehouse_code, "day": f"{local(request.start_at):%d.%m.}", "start": f"{local(request.start_at):%H:%M}",
              "end": f"{local(request.end_at):%H:%M}", "n": request.headcount}
    return subject.format(**values)[:200], body.format(**values)


def _timesheet_hours(db: Session, employee_id: int, start: date, end: date) -> float:
    """Recorded working time (rows not rejected) on the days start ≤ day < end."""
    from backend.models.timesheet import Timesheet
    return float(db.scalar(select(func.coalesce(func.sum(Timesheet.hours), 0.0)).where(
        Timesheet.employee_id == employee_id, Timesheet.work_date >= start, Timesheet.work_date < end,
        Timesheet.approval_status != "rejected")) or 0.0)


def average_day_hours(db: Session, employee_id: int, day: date, extra: float = 0.0) -> float:
    """Hours per working day (Monday to Saturday) over the AVERAGE_WEEKS before ``day``, with ``extra`` hours added."""
    total = _timesheet_hours(db, employee_id, day - timedelta(weeks=AVERAGE_WEEKS), day) + extra
    return total / (AVERAGE_WEEKS * 6)


def _last_clock_out(db: Session, employee_id: int) -> Optional[tuple[date, datetime]]:
    """(work date, UTC instant) of the person's last event when that is a clock-out that ended a shift."""
    from backend.models.clock import ClockEvent
    last = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id)
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))
    if last is None or last.clock_type != "out" or shifts.is_break(last):
        return None
    return last.work_date, shifts.instants(shift_limits.day_events(db, employee_id, last.work_date))[-1]


def exclusion(db: Session, employee: Employee, request, now: datetime, *, own_offer_id: Optional[int] = None) -> Optional[str]:
    """Why this person of the site is not offered the shift (or may not accept it any more); None = may take it."""
    if not employee.relief_available:
        return "没有登记愿意接临时班"
    account = db.get(User, employee.user_id) if employee.user_id else None
    if account is None or not account.is_active:
        return "没有可用的登录账号，收不到邀请"
    day, duration = request.work_date, hours_of(request)
    from backend.models.personnel import LeaveRecord
    if db.scalar(select(LeaveRecord.id).where(LeaveRecord.employee_id == employee.id, LeaveRecord.status == "approved",
                                              LeaveRecord.start_date <= day, LeaveRecord.end_date >= day).limit(1)):
        return "当天请假"
    state = shifts.state(db, employee.id, now.replace(tzinfo=timezone.utc))
    if state["state"] in ("on", "break") and request.start_at - now < timedelta(hours=shift_limits.rest_minimum()):
        return "正在上班"
    overlapping = select(ReliefOffer.id).join(ReliefRequest, ReliefRequest.id == ReliefOffer.request_id).where(
        ReliefOffer.employee_id == employee.id, ReliefOffer.status == "accepted", ReliefRequest.status.in_(["open", "filled"]),
        ReliefRequest.start_at < request.end_at, ReliefRequest.end_at > request.start_at)
    if own_offer_id is not None:
        overlapping = overlapping.where(ReliefOffer.id != own_offer_id)
    if db.scalar(overlapping.limit(1)):
        return "这段时间已经接了别的临时班"
    limit = shift_limits.daily_limit()
    last_out = _last_clock_out(db, employee.id)
    if last_out is not None and last_out[0] < day:
        rest = (request.start_at - last_out[1]).total_seconds() / 3600
        if rest < shift_limits.rest_minimum():
            return f"休息不足 {shift_limits.rest_minimum():g} 小时（上一班 {local(last_out[1]):%H:%M} 下班）"
    events = shift_limits.day_events(db, employee.id, day)
    worked = shift_limits.worked_seconds(events, now) / 3600 if events else 0.0
    if worked + duration > limit + 1e-6:
        return f"当天会超过 {limit:g} 小时（已工作 {worked:.1f} 小时）"
    week_start = day - timedelta(days=day.weekday())
    week = _timesheet_hours(db, employee.id, week_start, day) + worked + duration
    if week > WEEK_HOURS + 1e-6:
        return f"这一周会超过 {WEEK_HOURS:g} 小时"
    if average_day_hours(db, employee.id, day, worked + duration) > AVERAGE_DAY_HOURS + 1e-6:
        return f"近 {AVERAGE_WEEKS} 周平均已到每天 {AVERAGE_DAY_HOURS:g} 小时，要先补休"
    from backend.services import prestart, short_term
    try:
        short_term.check_new_day(db, employee, day)
    except HTTPException:
        return "短期用工的天数已满"
    if prestart.first_shift_blockers(db, employee, day):
        return "岗前手续还没办完"
    from backend.routers.work_jobs import placement
    from backend.services.work_jobs import unpackaged_aueg_refusal
    if request.work_package_id:
        if placement(db, employee.id, request.work_package_id) is None:
            return "没有派驻到这个工作包"
    elif unpackaged_aueg_refusal(db, None, [employee], day):
        return "当天有派遣派驻：要人时选上他派驻的工作包才能问他"
    if request.operation_type_id:
        from backend.services.qualification import check_qualified
        problems = check_qualified(db, [employee], request.operation_type_id, request.work_package_id, day)
        if problems:
            return "资质不够：" + problems[0]["message"]
    return None


def site_staff(db: Session, warehouse_code: str, day: date) -> list[Employee]:
    """Active own employees of the site tier who belong to this site that day."""
    from backend.routers.clock import employee_site_codes
    from backend.services.org import TIER_SITE, employee_tier
    people = db.scalars(select(Employee).where(Employee.status == "active").order_by(Employee.name, Employee.id)).all()
    return [e for e in people if (e.source_type or "own") == "own" and employee_tier(db, e) == TIER_SITE
            and warehouse_code in employee_site_codes(db, e, day)]


def candidates(db: Session, request, now: datetime) -> tuple[list[Employee], list[dict]]:
    """(who is offered the shift, [{employee_id, name, emp_no, reason}] for everyone else of the site)."""
    eligible, excluded = [], []
    for employee in site_staff(db, request.warehouse_code, request.work_date):
        reason = exclusion(db, employee, request, now)
        if reason is None:
            eligible.append(employee)
        else:
            excluded.append({"employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no, "reason": reason})
    return eligible, excluded


def _message(db: Session, employee: Employee, request, kind: str) -> None:
    account = db.get(User, employee.user_id) if employee.user_id else None
    if account is None or not account.is_active:
        return
    subject, body = _texts(request, account.lang, kind)
    db.add(SystemMessage(sender="system", sender_display="替岗", recipient=account.username, subject=subject, body=body,
                         msg_type="task" if kind == "offer" else "alert", priority="high"))


def _tell_site(db: Session, request, subject: str, body: str) -> None:
    """The person who asked, and the site leads."""
    from backend.models.work_job import LiveIssue
    from backend.services.live_issues import site_leads
    names = {u.username for u in site_leads(db, LiveIssue(warehouse_code=request.warehouse_code, employee_id=None, job_id=None))}
    if request.created_by_username:
        names.add(request.created_by_username)
    for username in sorted(names):
        db.add(SystemMessage(sender="system", sender_display="替岗", recipient=username, subject=subject[:200], body=body,
                             msg_type="alert", priority="high"))


def label(request) -> str:
    return f"{request.warehouse_code} {local(request.start_at):%d.%m. %H:%M}–{local(request.end_at):%H:%M}"


def create(db: Session, user, *, warehouse_code: str, work_date: date, start: str, end: str, headcount: int,
           work_package_id: Optional[int] = None, operation_type_id: Optional[int] = None, note: Optional[str] = None,
           source: str = "manual", now: Optional[datetime] = None) -> tuple[ReliefRequest, list[Employee], list[dict]]:
    now = now or utcnow()
    start_at, end_at = window(work_date, start, end)
    if end_at <= now:
        raise HTTPException(400, "这个时间段已经过去了")
    duration = (end_at - start_at).total_seconds() / 3600
    if duration < 1 or duration > shift_limits.daily_limit():
        raise HTTPException(400, f"临时班最短 1 小时，最长 {shift_limits.daily_limit():g} 小时")
    request = ReliefRequest(request_no=f"RLF-{secrets.token_hex(4).upper()}", warehouse_code=warehouse_code, work_date=work_date,
                            start_at=start_at, end_at=end_at, headcount=headcount, work_package_id=work_package_id,
                            operation_type_id=operation_type_id, note=(note or "").strip() or None, source=source, status="open",
                            created_by=getattr(user, "display_name", None) or getattr(user, "username", None),
                            created_by_username=getattr(user, "username", None))
    db.add(request)
    db.flush()
    eligible, excluded = candidates(db, request, now)
    for employee in eligible:
        db.add(ReliefOffer(request_id=request.id, employee_id=employee.id, status="offered", offered_at=now))
        _message(db, employee, request, "offer")
    db.flush()
    return request, eligible, excluded


def _own_offer(db: Session, employee: Employee, offer_id: int) -> tuple[ReliefOffer, ReliefRequest]:
    offer = db.scalar(select(ReliefOffer).where(ReliefOffer.id == offer_id).with_for_update())
    if offer is None or offer.employee_id != employee.id:
        raise HTTPException(404, "没有这个临时班邀请")
    request = db.scalar(select(ReliefRequest).where(ReliefRequest.id == offer.request_id).with_for_update())
    return offer, request


def accepted_count(db: Session, request_id: int) -> int:
    return db.scalar(select(func.count(ReliefOffer.id)).where(ReliefOffer.request_id == request_id,
                                                              ReliefOffer.status == "accepted")) or 0


def accept(db: Session, employee: Employee, offer_id: int, now: Optional[datetime] = None) -> ReliefOffer:
    now = now or utcnow()
    offer, request = _own_offer(db, employee, offer_id)
    if offer.status == "accepted":
        return offer
    if offer.status != "offered" or request.status != "open" or now >= request.end_at:
        raise HTTPException(409, "名额已满，或这个临时班已经取消")
    if exclusion(db, employee, request, now, own_offer_id=offer.id) is not None:
        offer.status, offer.answered_at = "closed", now
        db.commit()
        raise HTTPException(409, "这个临时班你现在不能接了（休息时间或工时上限）：有疑问请找驻仓经理")
    offer.status, offer.answered_at = "accepted", now
    db.flush()
    taken = accepted_count(db, request.id)
    if taken >= request.headcount:
        request.status = "filled"
        for other in db.scalars(select(ReliefOffer).where(ReliefOffer.request_id == request.id, ReliefOffer.status == "offered")).all():
            other.status = "closed"
    _tell_site(db, request, f"[替岗] {employee.name} 接了：{label(request)}",
               f"{employee.name}（{employee.emp_no}）接了临时班 {label(request)}，已接 {taken} / {request.headcount} 人。"
               "到了以后在门口扫码上班，再给他派工。")
    return offer


def decline(db: Session, employee: Employee, offer_id: int, now: Optional[datetime] = None) -> ReliefOffer:
    offer, _ = _own_offer(db, employee, offer_id)
    if offer.status == "offered":
        offer.status, offer.answered_at = "declined", now or utcnow()
    return offer


def withdraw(db: Session, employee: Employee, offer_id: int, now: Optional[datetime] = None) -> ReliefOffer:
    """The worker takes an acceptance back (before the shift starts): the place is open again and offered again."""
    now = now or utcnow()
    offer, request = _own_offer(db, employee, offer_id)
    if offer.status != "accepted":
        raise HTTPException(409, "你没有接这个临时班")
    if now >= request.start_at:
        raise HTTPException(409, "临时班已经开始，不能在这里取消：请直接联系驻仓经理")
    offer.status, offer.answered_at = "withdrawn", now
    db.flush()
    if request.status == "filled":
        request.status = "open"
        for other in db.scalars(select(ReliefOffer).where(ReliefOffer.request_id == request.id, ReliefOffer.status == "closed",
                                                          ReliefOffer.answered_at.is_(None))).all():
            other.status = "offered"
    taken = accepted_count(db, request.id)
    _tell_site(db, request, f"[替岗] {employee.name} 不来了：{label(request)}",
               f"{employee.name}（{employee.emp_no}）取消了临时班 {label(request)}，现在已接 {taken} / {request.headcount} 人，"
               f"还差 {request.headcount - taken} 人。")
    return offer


def cancel(db: Session, request: ReliefRequest, actor: str, now: Optional[datetime] = None) -> None:
    if request.status not in ("open", "filled"):
        raise HTTPException(409, "这个需求已经结束")
    now = now or utcnow()
    request.status, request.closed_at, request.closed_by = "cancelled", now, actor
    for offer in db.scalars(select(ReliefOffer).where(ReliefOffer.request_id == request.id,
                                                      ReliefOffer.status.in_(["offered", "accepted"]))).all():
        if offer.status == "accepted":
            employee = db.get(Employee, offer.employee_id)
            if employee is not None:
                _message(db, employee, request, "cancelled")
        offer.status = "closed"


def expire(db: Session, now: Optional[datetime] = None) -> int:
    """Requests whose shift is over: an unfilled one is expired, its unanswered offers closed."""
    now = now or utcnow()
    rows = db.scalars(select(ReliefRequest).where(ReliefRequest.status == "open", ReliefRequest.end_at <= now)).all()
    for request in rows:
        request.status, request.closed_at, request.closed_by = "expired", now, "系统（时间已过）"
        for offer in db.scalars(select(ReliefOffer).where(ReliefOffer.request_id == request.id, ReliefOffer.status == "offered")).all():
            offer.status = "closed"
    return len(rows)


def arrived(db: Session, request: ReliefRequest, employee_id: int) -> bool:
    """Did the person clock in at the site for this shift (from ARRIVAL_EARLY before its start)?"""
    events = shift_limits.day_events(db, employee_id, request.work_date)
    for event, at in zip(events, shifts.instants(events)):
        if event.clock_type == "in" and event.warehouse_code == request.warehouse_code and at >= request.start_at - ARRIVAL_EARLY:
            return True
    return False


def no_shows(db: Session, now: datetime) -> list[tuple[ReliefRequest, ReliefOffer, Employee]]:
    """Accepted and not there NO_SHOW_AFTER the start, while the shift still runs."""
    out = []
    for request in db.scalars(select(ReliefRequest).where(ReliefRequest.status.in_(["open", "filled"]),
                                                          ReliefRequest.start_at <= now - NO_SHOW_AFTER, ReliefRequest.end_at > now)).all():
        for offer in db.scalars(select(ReliefOffer).where(ReliefOffer.request_id == request.id, ReliefOffer.status == "accepted")).all():
            if not arrived(db, request, offer.employee_id):
                employee = db.get(Employee, offer.employee_id)
                if employee is not None:
                    out.append((request, offer, employee))
    return out


def view(db: Session, request: ReliefRequest, *, names: bool = True) -> dict:
    offers = db.scalars(select(ReliefOffer).where(ReliefOffer.request_id == request.id).order_by(ReliefOffer.id)).all()
    people = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_([o.employee_id for o in offers] or [-1]))).all()}
    count = lambda status: sum(1 for o in offers if o.status == status)   # noqa: E731
    here = {o.employee_id for o in offers if o.status == "accepted" and arrived(db, request, o.employee_id)}
    out = {"id": request.id, "request_no": request.request_no, "warehouse_code": request.warehouse_code,
           "work_date": request.work_date.isoformat(), "start": f"{local(request.start_at):%H:%M}", "end": f"{local(request.end_at):%H:%M}",
           "start_at": request.start_at.isoformat() + "Z", "end_at": request.end_at.isoformat() + "Z",
           "hours": round(hours_of(request), 1), "headcount": request.headcount, "status": request.status, "note": request.note,
           "source": request.source, "work_package_id": request.work_package_id, "operation_type_id": request.operation_type_id,
           "created_by": request.created_by, "created_at": request.created_at.isoformat() + "Z",
           "offered": len(offers), "waiting": count("offered"), "accepted": count("accepted"), "declined": count("declined"),
           "arrived": len(here), "missing": max(0, request.headcount - count("accepted"))}
    if names:
        out["people"] = [{"offer_id": o.id, "employee_id": o.employee_id, "name": people[o.employee_id].name if o.employee_id in people else "?",
                          "emp_no": people[o.employee_id].emp_no if o.employee_id in people else "", "status": o.status,
                          "arrived": o.employee_id in here} for o in offers]
    return out
