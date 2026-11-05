"""
Monthly working-time statements (Arbeitszeitnachweis) that employees confirm or dispute.

For every employee with recorded hours in a month the system issues a PDF listing each shift
with the clock-in/out times, totals, a checksum of the content and the journal head at the time
of issue. The employee confirms ("Die Angaben sind vollständig und richtig") or disputes with a
note in the worker portal; the action, time and source IP are stored and audit-logged.
If the underlying records change later, a new revision is issued and the old one is superseded.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import select

WEEKDAYS_DE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
AUTO_ISSUE_DAY = 3  # issue last month's statements from this day of the month (MiLoG: 7 days)


def period_bounds(period: str) -> tuple[date, date]:
    start = date.fromisoformat(period + "-01")
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return start, end


def _statement_lines(db, employee_id: int, start: date, end: date) -> list[dict]:
    from backend.models.clock import ClockEvent
    from backend.models.timesheet import Timesheet

    rows = db.scalars(select(Timesheet).where(
        Timesheet.employee_id == employee_id, Timesheet.work_date >= start, Timesheet.work_date <= end,
        Timesheet.approval_status != "rejected",
    ).order_by(Timesheet.work_date, Timesheet.start_time, Timesheet.id)).all()
    punches: dict[date, list[ClockEvent]] = defaultdict(list)
    for event in db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None),
            ClockEvent.employee_id == employee_id, ClockEvent.work_date >= start, ClockEvent.work_date <= end)
            .order_by(ClockEvent.work_date, ClockEvent.order_key)).all():
        punches[event.work_date].append(event)
    lines = []
    for t in rows:
        day = punches.get(t.work_date, [])
        first_in = next((e.clock_time[:5] for e in day if e.clock_type == "in"), None)
        last_out = next((e.clock_time[:5] for e in reversed(day) if e.clock_type == "out"), None)
        lines.append({
            "date": t.work_date.isoformat(), "weekday": WEEKDAYS_DE[t.work_date.weekday()],
            "warehouse": t.warehouse_code, "start": t.start_time, "end": t.end_time,
            "break_minutes": int(t.break_minutes or 0), "hours": round(float(t.hours or 0), 2),
            "ts_no": t.ts_no, "status": t.approval_status,
            "clock": f"{first_in or '—'}–{last_out or '—'}" if (first_in or last_out) else None,
        })
    return lines


def _content_hash(employee_id: int, period: str, lines: list[dict]) -> str:
    payload = json.dumps({"employee_id": employee_id, "period": period, "lines": lines},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def statement_pdf(company: dict, statement, employee, lines: list[dict]) -> bytes:
    from backend.services.finance_pdf import DocBuilder, de_date, num

    y, m = statement.period.split("-")
    d = DocBuilder(company, f"Arbeitszeitnachweis {m}/{y}")
    d.head([employee.name, *(employee.address or "").split(",")],
           [("Personalnummer", employee.emp_no), ("Zeitraum", f"{m}/{y}"), ("Nachweis-Nr.", statement.statement_no),
            ("Fassung", str(statement.revision)), ("Erstellt am", de_date(statement.generated_at or datetime.utcnow()))])
    d.para("Aufstellung Ihrer erfassten Arbeitszeiten (Beginn, Ende, Pausen und Dauer je Arbeitstag, "
           "§ 16 Abs. 2 ArbZG, § 17 MiLoG). „Stempelung“ zeigt die erste Kommen- und letzte Gehen-Buchung des Tages.",
           "small", 3)
    d.table(["Datum", "Tag", "Lager", "Beginn", "Ende", "Pause", "Stunden", "Stempelung"],
            [[de_date(date.fromisoformat(l["date"])), l["weekday"], l["warehouse"] or "", l["start"] or "", l["end"] or "",
              f"{l['break_minutes']} min" if l["break_minutes"] else "—", num(l["hours"]), l["clock"] or "—"]
             for l in lines],
            [22, 10, 18, 16, 16, 18, 20, 30], right_cols=(6,),
            totals=[("Arbeitstage", str(statement.work_days), False), ("Summe Stunden", num(statement.total_hours), True)])
    d.kv([("Prüfsumme (SHA-256)", statement.content_hash), ("Journal-Stand", statement.journal_head or "—")],
         widths=(40, 135))
    d.para("Bitte prüfen Sie die Angaben im Mitarbeiterportal unter „工时单 / Arbeitszeitnachweis“. Mit „Bestätigen“ "
           "erklären Sie, dass die Aufstellung vollständig und richtig ist. Bei Abweichungen wählen Sie „Widerspruch“ "
           "und beschreiben Sie diese – die Personalabteilung prüft und erstellt bei Bedarf eine neue Fassung. "
           "Sie können Ihre Einzelbuchungen jederzeit im Portal einsehen und exportieren.", "small", 2)
    d.para("请在员工端「工时单」中核对：确认表示本月记录完整无误；如有出入请选择「提出异议」并写明原因。", "small")
    return d.build()


def issue_statement(db, employee, period: str, actor: str) -> Optional[object]:
    """Issue (or re-issue) the statement for one employee; returns None when nothing changed."""
    from backend.models.time_audit import TimeRecordAudit, WorkTimeStatement
    from backend.services import settings_store
    from backend.services.file_store import store_bytes
    from backend.services.sequence import next_sequence_no

    start, end = period_bounds(period)
    lines = _statement_lines(db, employee.id, start, end)
    if not lines:
        return None
    content_hash = _content_hash(employee.id, period, lines)
    latest = db.scalar(select(WorkTimeStatement).where(
        WorkTimeStatement.employee_id == employee.id, WorkTimeStatement.period == period)
        .order_by(WorkTimeStatement.revision.desc()))
    if latest and latest.content_hash == content_hash and latest.status != "superseded":
        return None
    if latest and latest.status != "superseded":
        latest.status = "superseded"
    statement = WorkTimeStatement(
        statement_no=next_sequence_no(db, WorkTimeStatement, WorkTimeStatement.statement_no,
                                      f"AZN-{period.replace('-', '')}-", width=5),
        employee_id=employee.id, period=period, revision=(latest.revision + 1) if latest else 1,
        lines=json.dumps(lines, ensure_ascii=False), total_hours=round(sum(l["hours"] for l in lines), 2),
        work_days=len({l["date"] for l in lines}), content_hash=content_hash,
        journal_head=db.scalar(select(TimeRecordAudit.entry_hash).order_by(TimeRecordAudit.id.desc()).limit(1)),
        status="issued", generated_by=actor, generated_at=datetime.utcnow(),
    )
    db.add(statement)
    db.flush()
    pdf = statement_pdf(settings_store.get_all(), statement, employee, lines)
    blob = store_bytes(db, pdf, f"Arbeitszeitnachweis_{period}_{employee.emp_no}_v{statement.revision}.pdf",
                       "application/pdf", actor)
    statement.file_id, statement.pdf_sha256 = blob.id, blob.sha256
    return statement


def issue_period(db, period: str, actor: str, employee_ids: Optional[list[int]] = None) -> dict:
    from backend.models.employee import Employee
    from backend.models.timesheet import Timesheet

    start, end = period_bounds(period)
    ids = select(Timesheet.employee_id).where(Timesheet.work_date >= start, Timesheet.work_date <= end,
                                              Timesheet.approval_status != "rejected").distinct()
    stmt = select(Employee).where(Employee.id.in_(ids))
    if employee_ids is not None:
        stmt = stmt.where(Employee.id.in_(employee_ids or [-1]))
    issued = unchanged = 0
    for employee in db.scalars(stmt.order_by(Employee.emp_no)).all():
        if issue_statement(db, employee, period, actor):
            issued += 1
        else:
            unchanged += 1
    db.commit()
    return {"period": period, "issued": issued, "unchanged": unchanged}


def generate_due_statements(db) -> int:
    """Hourly job: issue last month's statements once the month is closed (from day 3)."""
    from backend.models.time_audit import WorkTimeStatement
    from backend.services.access import business_date

    today = business_date()
    if today.day < AUTO_ISSUE_DAY:
        return 0
    previous = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    if db.scalar(select(WorkTimeStatement.id).where(WorkTimeStatement.period == previous).limit(1)):
        return 0
    return issue_period(db, previous, "系统（月度自动）")["issued"]


def statement_dict(statement, employee=None, include_lines: bool = False) -> dict:
    d = {"id": statement.id, "statement_no": statement.statement_no, "employee_id": statement.employee_id,
         "period": statement.period, "revision": statement.revision, "total_hours": statement.total_hours,
         "work_days": statement.work_days, "content_hash": statement.content_hash,
         "journal_head": statement.journal_head, "pdf_sha256": statement.pdf_sha256, "status": statement.status,
         "generated_by": statement.generated_by,
         "generated_at": statement.generated_at.isoformat() + "Z" if statement.generated_at else None,
         "worker_action_at": statement.worker_action_at.isoformat() + "Z" if statement.worker_action_at else None,
         "worker_note": statement.worker_note, "resolved_by": statement.resolved_by,
         "resolution_note": statement.resolution_note}
    if employee is not None:
        d.update({"emp_no": employee.emp_no, "emp_name": employee.name})
    if include_lines:
        d["lines"] = json.loads(statement.lines or "[]")
    return d
