"""
渊博579 HR V7 — Dispatch Demands & Talent Pool Router
/api/v1/dispatch and /api/v1/talent
"""
from __future__ import annotations
import json
from datetime import date, datetime
from typing import Optional, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Body
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from backend.database import get_db
from backend.models.dispatch import DispatchDemand, TalentPool
from backend.models.hr_management import TalentDemandMatch, TalentSourceEvent
from backend.models.user import User
from backend.middleware.auth import get_current_user
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services.access import business_date, effective_warehouse_codes, require_warehouse_scope

dispatch_router = APIRouter(prefix="/api/v1/dispatch", tags=["dispatch"])
talent_router = APIRouter(prefix="/api/v1/talent", tags=["talent"])


def _visible_warehouses(db: Session, user: User) -> Optional[set[str]]:
    return effective_warehouse_codes(db, user)


def _validate_demand_warehouse(db: Session, user: User, value: Optional[str]) -> Optional[str]:
    code = (value or "").strip().upper() or None
    visible = _visible_warehouses(db, user)
    if visible is not None:
        if not code:
            raise HTTPException(422, "A warehouse is required for a scoped dispatch demand")
        require_warehouse_scope(db, user, code)
    return code


def _require_demand_scope(db: Session, user: User, demand: DispatchDemand) -> None:
    visible = _visible_warehouses(db, user)
    code = (demand.warehouse_code or "").strip().upper()
    if visible is not None and (not code or code not in visible):
        raise HTTPException(404, "Dispatch demand not found")


def _preferred_warehouse_codes(talent: TalentPool) -> set[str]:
    raw = talent.preferred_warehouses or ""
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError, json.JSONDecodeError):
        values = [part.strip() for part in str(raw).split(",")]
    if isinstance(values, str):
        values = [part.strip() for part in values.split(",")]
    if not isinstance(values, list):
        return set()
    return {str(value).strip().upper() for value in values if str(value).strip()}


def _normalize_talent_scope(db: Session, user: User, payload: dict, *, required: bool = False) -> dict:
    visible = _visible_warehouses(db, user)
    if "preferred_warehouses" not in payload:
        if visible is not None and required:
            raise HTTPException(422, "Select at least one warehouse for a scoped talent record")
        return payload
    raw = payload.get("preferred_warehouses")
    if raw is None:
        codes = set()
    elif isinstance(raw, list):
        codes = {str(value).strip().upper() for value in raw if str(value).strip()}
    else:
        try:
            values = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            values = [part.strip() for part in str(raw).split(",")]
        if isinstance(values, str):
            values = [part.strip() for part in values.split(",")]
        codes = {str(value).strip().upper() for value in values if str(value).strip()} if isinstance(values, list) else set()

    if visible is not None:
        if not codes:
            raise HTTPException(422, "Select at least one warehouse for a scoped talent record")
        if not codes.issubset(visible):
            raise HTTPException(403, "Talent warehouse preference is outside the account's scope")
    if "preferred_warehouses" in payload:
        payload["preferred_warehouses"] = json.dumps(sorted(codes), ensure_ascii=False) if codes else None
    return payload


def _require_talent_scope(db: Session, user: User, talent: TalentPool) -> None:
    visible = _visible_warehouses(db, user)
    codes = _preferred_warehouse_codes(talent)
    if visible is not None and (not codes or not codes.issubset(visible)):
        raise HTTPException(404, "Talent not found")


def _next_demand_no(db: Session) -> str:
    return next_sequence_no(db, DispatchDemand, DispatchDemand.demand_no, make_prefix("DD"))


# ─── Dispatch Demands ────────────────────────────────────────────────────────

@dispatch_router.get("")
def list_demands(
    status: Optional[str] = Query(None),
    warehouse_code: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    skip: int = 0, limit: int = 200,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    stmt = select(DispatchDemand).order_by(DispatchDemand.created_at.desc())
    visible = _visible_warehouses(db, user)
    if visible is not None:
        stmt = stmt.where(
            DispatchDemand.warehouse_code.in_(visible) if visible else DispatchDemand.id == -1
        )
    if warehouse_code and visible is not None and warehouse_code.strip().upper() not in visible:
        raise HTTPException(403, "Warehouse scope violation")
    if status:
        stmt = stmt.where(DispatchDemand.status == status)
    if warehouse_code:
        stmt = stmt.where(DispatchDemand.warehouse_code == warehouse_code)
    if priority:
        stmt = stmt.where(DispatchDemand.priority == priority)
    rows = db.scalars(stmt.offset(skip).limit(limit)).all()
    return [_demand_dict(r) for r in rows]


DEMAND_STATUSES = {"open", "recruiting", "filled", "closed", "cancelled", "completed"}


def _clean_demand_payload(payload: dict, current: Optional[DispatchDemand] = None) -> dict:
    """Type-check the free-form demand body before it reaches the ORM (dates, counts, rates, status)."""
    out = dict(payload)
    for key in ("start_date", "end_date"):
        if key in out and out[key] not in (None, ""):
            try:
                out[key] = out[key] if isinstance(out[key], date) else date.fromisoformat(str(out[key])[:10])
            except ValueError:
                raise HTTPException(422, f"{key} 日期格式应为 YYYY-MM-DD")
        elif key in out:
            out[key] = None
    for key, minimum in (("headcount", 1), ("matched_count", 0)):
        if key in out and out[key] is not None:
            try:
                out[key] = int(out[key])
            except (TypeError, ValueError):
                raise HTTPException(422, f"{key} 必须是整数")
            if out[key] < minimum:
                raise HTTPException(422, f"{key} 不能小于 {minimum}")
    if out.get("client_rate") not in (None, ""):
        try:
            out["client_rate"] = float(out["client_rate"])
        except (TypeError, ValueError):
            raise HTTPException(422, "client_rate 必须是数字")
        if out["client_rate"] < 0:
            raise HTTPException(422, "client_rate 不能为负")
    if "status" in out and out["status"] not in DEMAND_STATUSES:
        raise HTTPException(422, "未知需求状态")
    start = out.get("start_date", current.start_date if current else None)
    end = out.get("end_date", current.end_date if current else None)
    if start and end and end < start:
        raise HTTPException(422, "结束日期早于开始日期")
    return out


@dispatch_router.post("", status_code=201)
def create_demand(
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    allowed = {
        "biz_line", "warehouse_code", "position", "headcount",
        "start_date", "end_date", "shift_pattern", "client_settlement_type",
        "client_rate", "priority", "requester", "notes",
    }
    payload = _clean_demand_payload({k: v for k, v in body.items() if k in allowed})
    payload["warehouse_code"] = _validate_demand_warehouse(db, user, payload.get("warehouse_code"))
    d = DispatchDemand(
        demand_no=_next_demand_no(db),
        created_by=user.username,
        **payload,
    )
    db.add(d)
    db.commit()
    db.refresh(d)
    return _demand_dict(d)


@dispatch_router.put("/{demand_id}")
def update_demand(
    demand_id: int,
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    d = db.get(DispatchDemand, demand_id)
    if not d:
        raise HTTPException(404, "Not found")
    _require_demand_scope(db, user, d)
    allowed = {
        "biz_line", "warehouse_code", "position", "headcount",
        "start_date", "end_date", "shift_pattern", "client_settlement_type",
        "client_rate", "matched_count", "status", "priority", "requester", "notes",
    }
    body = _clean_demand_payload({k: v for k, v in body.items() if k in allowed}, d)
    if "warehouse_code" in body:
        body["warehouse_code"] = _validate_demand_warehouse(db, user, body["warehouse_code"])
    for k, v in body.items():
        setattr(d, k, v)
    db.commit()
    db.refresh(d)
    return _demand_dict(d)


@dispatch_router.delete("/{demand_id}", status_code=204)
def delete_demand(
    demand_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(403, "Admin only")
    d = db.get(DispatchDemand, demand_id)
    if not d:
        raise HTTPException(404, "Not found")
    db.delete(d)
    db.commit()


@dispatch_router.get("/stats")
def demand_stats(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Funnel stats for dispatch demands."""
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    visible = _visible_warehouses(db, user)
    scoped = select(DispatchDemand)
    if visible is not None:
        scoped = scoped.where(
            DispatchDemand.warehouse_code.in_(visible) if visible else DispatchDemand.id == -1
        )
    rows = db.execute(
        select(DispatchDemand.status, func.count(DispatchDemand.id).label("cnt"))
        .where(DispatchDemand.id.in_(scoped.with_only_columns(DispatchDemand.id)))
        .group_by(DispatchDemand.status)
    ).all()
    status_counts = {r.status: r.cnt for r in rows}
    total_headcount = db.scalar(
        select(func.sum(DispatchDemand.headcount))
        .where(
            DispatchDemand.status.in_(["open", "recruiting"]),
            DispatchDemand.id.in_(scoped.with_only_columns(DispatchDemand.id)),
        )
    ) or 0
    matched = db.scalar(
        select(func.sum(DispatchDemand.matched_count))
        .where(
            DispatchDemand.status.in_(["open", "recruiting", "filled"]),
            DispatchDemand.id.in_(scoped.with_only_columns(DispatchDemand.id)),
        )
    ) or 0
    return {
        "by_status": status_counts,
        "open_headcount": total_headcount,
        "matched_count": matched,
        "fill_rate": round(matched / total_headcount * 100, 1) if total_headcount > 0 else 0,
    }


@dispatch_router.get("/arbzg-rules")
def arbzg_rules(user: User = Depends(get_current_user)):
    """Return current ArbZG thresholds and Zeitkonto limits."""
    if user.role not in {"admin", "hr", "mgr", "fin"}:
        raise HTTPException(403, "Forbidden")
    from backend.services.compliance import ARBZG, ZEITKONTO
    return {"arbzg": ARBZG, "zeitkonto": ZEITKONTO}


@dispatch_router.get("/{demand_id}")
def get_demand(
    demand_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    d = db.get(DispatchDemand, demand_id)
    if not d:
        raise HTTPException(404, "Not found")
    _require_demand_scope(db, user, d)
    return _demand_dict(d)


def _demand_dict(d: DispatchDemand) -> dict:
    return {
        "id": d.id,
        "demand_no": d.demand_no,
        "biz_line": d.biz_line,
        "warehouse_code": d.warehouse_code,
        "position": d.position,
        "headcount": d.headcount,
        "start_date": d.start_date.isoformat() if d.start_date else None,
        "end_date": d.end_date.isoformat() if d.end_date else None,
        "shift_pattern": d.shift_pattern,
        "client_settlement_type": d.client_settlement_type,
        "client_rate": d.client_rate,
        "matched_count": d.matched_count,
        "status": d.status,
        "priority": d.priority,
        "requester": d.requester,
        "notes": d.notes,
        "created_by": d.created_by,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "updated_at": d.updated_at.isoformat() if d.updated_at else None,
    }


# ─── Talent Pool ─────────────────────────────────────────────────────────────

@talent_router.get("")
def list_talent(
    pool_status: Optional[str] = Query(None),
    source_type: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    biz_line: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    skip: int = 0, limit: int = 200,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    stmt = select(TalentPool).order_by(TalentPool.created_at.desc())
    if pool_status:
        stmt = stmt.where(TalentPool.pool_status == pool_status)
    if source_type:
        stmt = stmt.where(TalentPool.source_type == source_type)
    if source:
        stmt = stmt.where(TalentPool.source == source)
    if biz_line:
        stmt = stmt.where(TalentPool.preferred_biz_line == biz_line)
    if q:
        stmt = stmt.where(TalentPool.name.ilike(f"%{q}%"))
    visible = _visible_warehouses(db, user)
    if visible is not None:
        rows = db.scalars(stmt).all()
        rows = [
            row for row in rows
            if (codes := _preferred_warehouse_codes(row)) and codes.issubset(visible)
        ][skip:skip + limit]
    else:
        rows = db.scalars(stmt.offset(skip).limit(limit)).all()
    return [_talent_dict(row, visible) for row in rows]


@talent_router.post("", status_code=201)
def create_talent(
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    if not body.get("name"):
        raise HTTPException(400, "name required")
    allowed = {
        "name", "phone", "email", "nationality", "source_type", "supplier_id",
        "source", "source_detail", "consent_status", "consent_recorded_on", "consent_expires_on",
        "availability_date", "preferred_shift", "preferred_biz_line", "preferred_warehouses", "position",
        "expected_rate", "languages", "skills", "pool_status",
        "match_score", "referrer", "notes",
    }
    payload = {k: v for k, v in body.items() if k in allowed}
    if payload.get("pool_status") == "hired":
        raise HTTPException(422, "Use the personnel hire workflow to create an employee record")
    for field in ("consent_recorded_on", "consent_expires_on", "availability_date"):
        if isinstance(payload.get(field), str) and payload[field]:
            payload[field] = date.fromisoformat(payload[field])
    if payload.get("consent_status") not in (None, "not_recorded", "granted", "withdrawn", "expired"):
        raise HTTPException(422, "Invalid consent_status")
    payload = _normalize_talent_scope(db, user, payload, required=True)
    t = TalentPool(
        created_by=user.username,
        **payload,
    )
    db.add(t)
    db.flush()
    db.add(TalentSourceEvent(
        candidate_id=t.id,
        channel=t.source or "manual",
        source_detail=t.source_detail,
        action="registered",
        occurred_on=business_date(),
        consent_status=t.consent_status or "not_recorded",
        consent_recorded_on=t.consent_recorded_on,
        consent_expires_on=t.consent_expires_on,
        created_by=user.username,
    ))
    db.commit()
    db.refresh(t)
    return _talent_dict(t)


@talent_router.put("/{talent_id}")
def update_talent(
    talent_id: int,
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    t = db.get(TalentPool, talent_id)
    if not t:
        raise HTTPException(404, "Not found")
    _require_talent_scope(db, user, t)
    allowed = {
        "name", "phone", "email", "nationality", "source_type", "supplier_id",
        "source", "source_detail", "consent_status", "consent_recorded_on", "consent_expires_on",
        "availability_date", "preferred_shift", "preferred_biz_line", "preferred_warehouses", "position",
        "expected_rate", "languages", "skills", "pool_status",
        "match_score", "referrer", "notes",
    }
    payload = {k: v for k, v in body.items() if k in allowed}
    if payload.get("pool_status") == "hired" and t.pool_status != "hired":
        raise HTTPException(409, "Use the personnel hire workflow to create an employee record")
    for field in ("consent_recorded_on", "consent_expires_on", "availability_date"):
        if isinstance(payload.get(field), str) and payload[field]:
            payload[field] = date.fromisoformat(payload[field])
    if payload.get("consent_status") not in (None, "not_recorded", "granted", "withdrawn", "expired"):
        raise HTTPException(422, "Invalid consent_status")
    payload = _normalize_talent_scope(db, user, payload)
    old_source = (t.source, t.source_detail, t.consent_status)
    for k, v in payload.items():
        if k in allowed:
            setattr(t, k, v)
    if old_source != (t.source, t.source_detail, t.consent_status):
        db.add(TalentSourceEvent(
            candidate_id=t.id,
            channel=t.source or "manual",
            source_detail=t.source_detail,
            action="consent_updated" if old_source[2] != t.consent_status else "source_updated",
            occurred_on=business_date(),
            consent_status=t.consent_status or "not_recorded",
            consent_recorded_on=t.consent_recorded_on,
            consent_expires_on=t.consent_expires_on,
            created_by=user.username,
        ))
    db.commit()
    db.refresh(t)
    return _talent_dict(t, _visible_warehouses(db, user))


@talent_router.delete("/{talent_id}", status_code=204)
def delete_talent(
    talent_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(403, "Admin only")
    t = db.get(TalentPool, talent_id)
    if not t:
        raise HTTPException(404, "Not found")
    db.delete(t)
    db.commit()


@talent_router.get("/stats")
def talent_stats(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Funnel stats for talent pool."""
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    rows = db.scalars(select(TalentPool)).all()
    visible = _visible_warehouses(db, user)
    if visible is not None:
        rows = [
            row for row in rows
            if (codes := _preferred_warehouse_codes(row)) and codes.issubset(visible)
        ]
    by_status = {}
    for row in rows:
        by_status[row.pool_status] = by_status.get(row.pool_status, 0) + 1
    return {"by_status": by_status, "total": len(rows)}


@talent_router.post("/{talent_id}/match")
def match_talent_to_demand(
    talent_id: int,
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create or refresh a proposed candidate-to-demand match without hiring the candidate."""
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    t = db.get(TalentPool, talent_id)
    if not t:
        raise HTTPException(404, "Talent not found")
    _require_talent_scope(db, user, t)
    if t.pool_status in {"hired", "rejected"}:
        raise HTTPException(409, "This candidate cannot be matched in the current stage")
    if t.consent_status in {"withdrawn", "expired"}:
        raise HTTPException(409, "Candidate recruitment permission is withdrawn or expired")
    if t.consent_status == "granted" and t.consent_expires_on and t.consent_expires_on < business_date():
        raise HTTPException(409, "Candidate recruitment permission has expired; update the record before matching")

    demand_id = body.get("demand_id")
    if not demand_id:
        raise HTTPException(422, "demand_id required")
    demand = db.get(DispatchDemand, int(demand_id))
    if demand is None:
        raise HTTPException(404, "Dispatch demand not found")
    _require_demand_scope(db, user, demand)
    if demand.status in {"filled", "closed", "cancelled", "completed"}:
        raise HTTPException(409, "Dispatch demand is no longer open")

    preferred = _preferred_warehouse_codes(t)
    demand_warehouse = (demand.warehouse_code or "").strip().upper()
    if demand_warehouse and preferred and demand_warehouse not in preferred:
        raise HTTPException(422, "Talent is not available for the dispatch warehouse")
    if t.availability_date and getattr(demand, "start_date", None) and t.availability_date > demand.start_date:
        raise HTTPException(422, "Candidate availability starts after the demand start date")

    score = 0
    factors = []
    if demand_warehouse and demand_warehouse in preferred:
        score += 35
        factors.append({"key": "warehouse", "score": 35, "detail": demand_warehouse})
    elif not demand_warehouse or not preferred:
        score += 10
        factors.append({"key": "warehouse", "score": 10, "detail": "未指定偏好"})
    if t.preferred_biz_line and demand.biz_line and t.preferred_biz_line == demand.biz_line:
        score += 20
        factors.append({"key": "biz_line", "score": 20, "detail": t.preferred_biz_line})
    desired_position = str(getattr(demand, "position", None) or getattr(demand, "role", None) or "").strip().lower()
    candidate_position = str(t.position or "").strip().lower()
    if desired_position and candidate_position and (desired_position in candidate_position or candidate_position in desired_position):
        score += 25
        factors.append({"key": "position", "score": 25, "detail": t.position})
    required_skills = str(getattr(demand, "required_skills", None) or getattr(demand, "skills", None) or "").lower()
    candidate_skills = str(t.skills or "").lower()
    skill_hits = [word.strip() for word in required_skills.replace(";", ",").split(",") if word.strip() and word.strip() in candidate_skills]
    if skill_hits:
        points = min(20, 5 * len(skill_hits))
        score += points
        factors.append({"key": "skills", "score": points, "detail": skill_hits})
    score = min(100, score)

    match = db.scalar(select(TalentDemandMatch).where(
        TalentDemandMatch.candidate_id == t.id,
        TalentDemandMatch.demand_id == demand.id,
    ))
    if match and match.status == "hired":
        raise HTTPException(409, "This candidate has already been hired for the demand")
    if match is None:
        match = TalentDemandMatch(
            candidate_id=t.id,
            demand_id=demand.id,
            created_by=user.username,
        )
        db.add(match)
    match.match_score = score
    match.factors_json = json.dumps(factors, ensure_ascii=False)
    match.status = "proposed"
    t.match_score = score
    if t.pool_status not in {"interviewing", "matched"}:
        t.pool_status = "matched"
    db.commit()
    return {
        "message": "match_proposed",
        "talent_id": t.id,
        "demand_id": demand.id,
        "match_score": score,
        "factors": factors,
        "status": match.status,
        "demand_matched_count": demand.matched_count,
    }

@talent_router.get("/{talent_id}")
def get_talent(
    talent_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "mgr"}:
        raise HTTPException(403, "Forbidden")
    t = db.get(TalentPool, talent_id)
    if not t:
        raise HTTPException(404, "Not found")
    _require_talent_scope(db, user, t)
    return _talent_dict(t, _visible_warehouses(db, user))


def _talent_dict(t: TalentPool, visible: Optional[set[str]] = None) -> dict:
    preferred = _preferred_warehouse_codes(t)
    if visible is not None:
        preferred &= visible
    preferred_warehouses = json.dumps(sorted(preferred), ensure_ascii=False) if preferred else None
    return {
        "id": t.id,
        "name": t.name,
        "phone": t.phone,
        "email": t.email,
        "nationality": t.nationality,
        "source_type": t.source_type,
        "source": t.source,
        "source_detail": t.source_detail,
        "consent_status": t.consent_status,
        "consent_recorded_on": t.consent_recorded_on.isoformat() if t.consent_recorded_on else None,
        "consent_expires_on": t.consent_expires_on.isoformat() if t.consent_expires_on else None,
        "availability_date": t.availability_date.isoformat() if t.availability_date else None,
        "preferred_shift": t.preferred_shift,
        "supplier_id": t.supplier_id,
        "preferred_biz_line": t.preferred_biz_line,
        "preferred_warehouses": preferred_warehouses if visible is not None else t.preferred_warehouses,
        "position": t.position,
        "expected_rate": t.expected_rate,
        "languages": t.languages,
        "skills": t.skills,
        "pool_status": t.pool_status,
        "match_score": t.match_score,
        "referrer": t.referrer,
        "notes": t.notes,
        "cv_file_id": t.cv_file_id,
        "created_by": t.created_by,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "updated_at": t.updated_at.isoformat() if t.updated_at else None,
    }


# ─── Compliance Check ─────────────────────────────────────────────────────────

@dispatch_router.post("/compliance-check")
def compliance_check(
    body: dict = Body(...),
    user: User = Depends(get_current_user),
):
    """
    ArbZG compliance check for a given employee's timesheet list.

    Body:
    {
        "timesheets": [
            {"date": "YYYY-MM-DD", "hours": 8.5, "start_time": "07:00", "end_time": "15:30"},
            ...
        ],
        "employee_id": 42,               // optional
        "zeitkonto_balance": 35.0        // optional
    }
    """
    from backend.services import compliance as cpl
    if user.role not in {"admin", "hr", "mgr", "fin"}:
        raise HTTPException(403, "Forbidden")
    timesheets = body.get("timesheets", [])
    if not isinstance(timesheets, list):
        raise HTTPException(400, "timesheets must be a list")
    employee_id = body.get("employee_id")
    zeitkonto_balance = body.get("zeitkonto_balance")
    result = cpl.audit_employee_timesheet(
        timesheets=timesheets,
        employee_id=employee_id,
        zeitkonto_balance=zeitkonto_balance,
    )
    return result
