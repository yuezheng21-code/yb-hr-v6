"""Scoped, conservative compensation of personnel transactions, never a payroll or legal decision."""
import hashlib
import json
from datetime import date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.finance import Payslip
from backend.models.hr_management import EmployeeOnboardingTask, EmployeeTrainingRecord, EmployeeCompensation
from backend.models.personnel import (EmployeeContract as Contract, EmployeeDocument as Document,
                                      PersonnelApproval as Approval, PersonnelApprovalAudit, EmployeeEvent, FileBlob)
from backend.models.personnel_correction import PersonnelSnapshot as Snapshot
from backend.services import may_work
from backend.services.access import business_date
from backend.services.paid_months import frozen_months, paid_months_unchanged


def pack(value):
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def fingerprint(row):
    return hashlib.sha256(pack({k.name: getattr(row, k.name) for k in row.__table__.columns}).encode()).hexdigest()


def snapshot(db, emp):
    db.flush()
    contracts = db.scalars(select(Contract).where(Contract.employee_id == emp.id)
                           .order_by(Contract.id).with_for_update().execution_options(populate_existing=True)).all()
    rates = db.scalars(select(EmployeeCompensation).where(EmployeeCompensation.employee_id == emp.id)
                       .order_by(EmployeeCompensation.id).with_for_update().execution_options(populate_existing=True))
    return dict(rates={str(row.id): dict(end=str(row.effective_until) if row.effective_until else None,
                                         status=row.status, digest=fingerprint(row)) for row in rates},
                leave=emp.leave_date.isoformat() if emp.leave_date else None,
                roster=hashlib.sha256(pack([emp.status, emp.join_date, emp.primary_warehouse, emp.position,
                                             emp.entity_id, emp.pay_type, emp.hourly_rate, emp.monthly_salary,
                                             emp.user_id, emp.source_type]).encode()).hexdigest(),
                contracts={str(c.id): dict(end=c.end_date.isoformat() if c.end_date else None, status=c.status,
                                           number=c.contract_no, switch=c.pay_switch_pending,
                                           digest=fingerprint(c)) for c in contracts})


def capture(db, emp, kind, target, prior):
    db.add(Snapshot(employee_id=emp.id, kind=kind, target_id=target, prior=pack(prior), applied=pack(snapshot(db, emp))))


def target_row(db, emp, kind, target_id):
    model = {"termination": Approval, "contract": Contract, "archive": Document}[kind]
    stmt = select(model).where(model.id == target_id, model.employee_id == emp.id)
    if kind == "termination":
        stmt = stmt.where(Approval.approval_type == "termination", Approval.status == "executed")
    if kind == "archive":
        stmt = stmt.where(Document.is_deleted.is_(False))
    row = db.scalar(stmt.with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, "原记录不存在或已失效")
    return row


def standalone(db, doc):
    if (doc.source != "upload" or doc.approval_id or doc.event_id or doc.template_id
            or doc.category not in {"id_doc", "work_permit", "certificate", "other", "application"}):
        return False
    return not any(db.scalar(select(m.id).where(m.document_id == doc.id).limit(1))
                   for m in (EmployeeOnboardingTask, EmployeeTrainingRecord, Payslip))


def preview(db, emp, kind, target, basis):
    out = {"target": target.id, "fingerprint": fingerprint(target), "blocks": [], "changes": [], "paid": []}
    blocks = out["blocks"]
    if basis == "manual":
        blocks.append("manual")
    if kind == "archive":
        out.update(title=target.title, category=target.category)
        if not standalone(db, target):
            blocks.append("linked")
        return out
    today = business_date()
    if emp.status != "active":
        blocks.append("inactive")
    if kind == "contract":
        day = target.start_date
        out.update(title=target.contract_no)
        linked = db.scalar(select(Document.id).join(EmployeeEvent, Document.event_id == EmployeeEvent.id)
                           .where(EmployeeEvent.contract_id == target.id).limit(1))
        if linked:
            blocks.append("linked")
        if target.signed_date or day <= today or target.status != "active" or target.contract_type == "ausbildung":
            blocks.append("contract")
    else:
        day = date.fromisoformat(json.loads(target.payload)["last_day"])
        out.update(title=f"#{target.id}")
        latest = db.scalar(select(Approval.id).where(Approval.employee_id == emp.id,
                           Approval.approval_type == "termination", Approval.status == "executed")
                           .order_by(Approval.executed_at.desc(), Approval.id.desc()).limit(1))
        if day < today or emp.leave_date != day or latest != target.id:
            blocks.append("ended")
    out.update(day=day.isoformat(), paid=frozen_months(db, emp.id, day))
    if out["paid"]:
        blocks.append("paid")
    snap = db.scalar(select(Snapshot).where(Snapshot.employee_id == emp.id, Snapshot.kind == kind,
                                            Snapshot.target_id == target.id))
    if snap is None:
        blocks.append("legacy")
        return out
    before, after = json.loads(snap.prior), json.loads(snap.applied)
    if snapshot(db, emp) != after:
        blocks.append("changed")
    if before["roster"] != after["roster"] or before["leave"] is not None:
        blocks.append("roster")
    for key, new in after["contracts"].items():
        old = before["contracts"].get(key)
        if new == old:
            continue
        out["changes"].append(dict(number=new["number"], current=new["end"], restore=old["end"] if old else None,
                                   status=old["status"] if old else "cancelled"))
    return out


def restore(db, emp, ticket, target, actor):
    if ticket.kind == "archive":
        blob = db.get(FileBlob, ticket.replacement_id)
        if not blob or not standalone(db, target):
            raise HTTPException(409, "请重新核对文件关联")
        new = Document(employee_id=emp.id, category=target.category, title=target.title, file_id=blob.id,
                       source="upload", uploaded_by=blob.uploaded_by, valid_until=target.valid_until,
                       notes=f"Correction #{ticket.id} · replaces #{target.id}")
        target.is_deleted, target.deleted_by, target.deleted_at = True, actor.username, datetime.utcnow()
        db.add(new)
        db.flush()
        ticket.new_document_id = new.id
        return
    snap = db.scalar(select(Snapshot).where(Snapshot.kind == ticket.kind, Snapshot.target_id == target.id,
                                            Snapshot.employee_id == emp.id))
    prior, applied = json.loads(snap.prior), json.loads(snap.applied)
    problems = may_work.employee_problems(db, emp.id)
    with paid_months_unchanged(db, emp):
        if ticket.kind == "termination":
            emp.leave_date = None
            db.add(PersonnelApprovalAudit(approval_id=target.id, action="corrected", actor=actor.username,
                                          note=f"Correction #{ticket.id}"))
        else:
            target.status, target.pay_switch_pending = "cancelled", False
            # Contract creation closes the existing pay row and creates one more.
            # Preserve the new row for audit but give it no covered days.
            for key, new in applied["rates"].items():
                old = prior["rates"].get(key)
                if old == new:
                    continue
                rate = db.get(EmployeeCompensation, int(key))
                if old is None:
                    rate.status = "cancelled"
                    rate.effective_until = rate.effective_from - timedelta(days=1)
                else:
                    rate.status = old["status"]
                    rate.effective_until = date.fromisoformat(old["end"]) if old["end"] else None
                    if fingerprint(rate) != old["digest"]:
                        raise HTTPException(409, "薪酬已变化，请人工核对")
        for key, old in prior["contracts"].items():
            if old == applied["contracts"][key]:
                continue
            c = db.get(Contract, int(key))
            c.end_date = date.fromisoformat(old["end"]) if old["end"] else None
            c.status, c.pay_switch_pending = old["status"], old["switch"]
            if fingerprint(c) != old["digest"]:
                raise HTTPException(409, "合同内容有其他变化，请人工核对")
        db.flush()
        if may_work.new_problems(db, emp.id, problems):
            raise HTTPException(409, "变更影响现有驻场，请先核对派遣安排")


def log_outcome(db, emp, ticket, actor):
    db.add(EmployeeEvent(employee_id=emp.id, event_type="note", event_date=ticket.effective_date,
                         title=f"人事纠错 #{ticket.id} · " + ("已执行" if ticket.state == "applied" else "人工办理已核验"),
                         created_by=actor.username))
