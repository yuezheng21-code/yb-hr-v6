"""退货与售后逐件记录 (per-unit return records): docs/逆向处理与售后维修专项方案.md 2.1 / 2.2 / 3.1 / 3.2 / 4.1 / 8.1,
modules W1 (one record per unit), W2 (configurable grades and dispositions, ext/grading.py), W4 (evidence enforced on the
server), W7 (return fees per step), W10 (work events to HR) and W12 (battery stop).

Two modes, one record (ReturnUnit):
  A — our stock: the unit belongs to a ReturnOrder. Stock is booked when a disposition is decided or executed: restock /
      repack_relabel are booked as available stock (+ putaway task) at release; every other disposition is booked on hold
      in a quarantine location as soon as it is decided (destroy etc. stay visible while they wait for approval) and the
      leaving ones (rtv, return_to_client, liquidation, donation, recycle, destroy, parts_harvest) go out at release with a
      handover reference. Stock legs never go to HR (to_hr=False): HR gets the work events below.
  B — the warehouse owner's stock: the unit belongs to a WorkTask released from a WorkOrder (the owner has no client
      profile here). No stock moves, no WMS fees (HR bills the work package per WorkPackageRate); results stay here for a
      later write-back to the owner's system.

Flow per unit: register (scan serial / IMEI one by one, or a quantity without serials) → [start] → inspect (use state,
accessories, lock, battery, platform code, photos) → [test: R05a scripted function test only] → grade (the unit's pinned
standard version) → disposition (approval for destroy / parts_harvest and what the standard lists) → [approve / reject]
→ [process: relabel / repack / clean] → release. Every change writes a ReturnUnitEvent (append-only, photo SHA-256).

Rules:
  · required photos per step come from the grade standard and are checked here; a refused step lists the missing kinds;
  · battery damaged / swollen at any step (or reported any time with battery-alert, which nobody is gated from: reporting a
    hazard is not work of a package) → status battery_quarantine at once, the flow stops, a critical exception is raised,
    mode A stock goes to the battery quarantine location (a quarantine location whose code starts with BATT; created as
    BATT-Q01 when missing). Only a worker whose HR snapshot shows a valid BATTERY assessment (ADR 1.3) handles it further:
    evidence while it is quarantined, and process / evidence / release (handover) of a unit packed as dangerous goods
    (battery_handled);
  · units of a completed mode B task take no more work (the task cannot be completed while units are open, main.py);
  · C / D (and any grade the standard marks not sellable) are never restocked, repacked for sale or sold as B-stock;
  · only a sealed unit goes back into the original SKU's sellable stock (restock / repack_relabel, UWG): an opened, used or
    refurbished sellable unit is B-stock (b_stock), booked on hold in quarantine with the channel in the hold reason, so
    normal outbound allocation (stock_status 'available' only) never ships it as new;
  · locked devices (activation lock / FRP / MDM / blacklist) are never sold, liquidated or donated; for lockable categories
    (standard lockable_categories, an IMEI counts) lock 'unknown' blocks the same dispositions until the lock is checked
    (sealed units may skip it when the standard says so);
  · storage devices (standard storage_categories, an IMEI counts) need a data judgement at inspection, and only leave for
    resale or a third party (DATA_BLOCKED) with no_storage / wiped / media_destroyed (sealed_no_data while sealed);
    return_to_client is allowed with data on it (the data is the client's) and is noted in the trail (warning in the
    answer of the disposition and of the battery judgement); a unit stopped in battery quarantine before its category /
    data judgement gets them from the BATTERY holder in the battery judgement (same rules; it cannot be inspected there);
  · the category is required at inspection (422 「先选品类」) and before grading; a unit whose category is still empty
    (registered without one, or from before this rule) counts as a storage and lockable device (fail-safe, ext/grading);
  · destroy / parts_harvest never without the client's approver (name, reason, product-or-waste decision); never automatic;
    an admin recording it gives the written approval's reference, never names our own staff as approver, and cannot
    approve a disposition the same account set (four eyes); apparel / footwear judged 'product' is destroyed only with an
    ESPR Art. 25 ground (grading.ESPR_EXEMPTIONS);
  · the disposition confirms the SOP checks of the unit's revision (sop_checks_confirmed) when that revision has checks;
  · a 隔离待定 unit (quarantine released, stock still held in quarantine) waits for the client's instruction: it can be
    inspected, graded and decided again (release-hold refuses every returns lot that is not sealed restock stock, UWG);
  · quick QC 退回货主 (legacy units) stays open (dispositioned) until each piece is released with a handover reference,
    which books it out (退回货主出库), like the per-unit flow;
  · repair is module swap only: the unit is queued as awaiting_repair (the repair order is the next stage), no component
    level repair and no electronic fault diagnosis (R05b);
  · worker accounts pass the existing hrsync gates on every step (gate_return in mode A, the task gate in mode B; a step
    whose HR operation has its own skills in the package is checked with that operation code too). The function test is
    work of the package mapped to task type 'repair' when such a mapping exists (company split 2026-11: tests and module
    swap repair are CDW, Dienstvertrag; receipt / inspection / grading / photos / relabel / repack are Yuan Bo,
    Werkvertrag — set by the work packages and mappings, never hard-coded here);
  · the SOP revision frozen on the work order / task is copied onto the unit when it is registered.

HR work events (contract C1): one per completed step per unit, qty 1, operator = the account's employee number, op
ret_<step>, work_ref ret:{unit id}:{step} (ret:{return id}:receipt for the parcel, sent by ext/returns.receive_return),
through the existing ERP outbox (ext/common.ledger → main.flush_outbox_once, which sends op / qty / work_ref only —
no SKU, serial or customer data). A step is sent once: the ledger's external_ref ext:ret:… is unique.

Fees (mode A, W7), deduplicated per unit + step, decided per client:
  · a client with a return_unit price pays return_unit per unit at completion; the core steps (return_inspect /
    return_grade / return_photo / return_video) are included and never charged on top; only the add-ons are charged per
    unit at the step: battery_handling (battery result 'packed' only, a false alarm is free), return_relabel /
    return_repack / return_clean, destroy_unit at the destroy handover;
  · a client without a return_unit price pays the core steps per unit at the step (plus the add-ons); a unit that was
    charged any core step is left out of return_unit (note on the fee) — no unit pays both;
  · the function test (and later repair / wipe / safety test) is CDW work invoiced by HR from the ret_test work event
    (REP_TEST): never charged to the WMS prepaid balance;
  · cancelling a unit (registered by mistake) reverses its posted per-step fees with a credit (unless the admin states the
    work was done, work_done).

Client view (data protection, AÜG): the trail shows clients the structured step label and result only (detail); free text
(notes, reasons) and staff / qualification text (employee numbers) are kept in separate event columns for staff. Webhooks
and the approval item carry a reason code, never the free-text reason. Label photos (outer_box, shipping_label: the end
customer's name and address) are not served to client accounts (ext/photos.py).

Concurrency: every step claims the unit first (_claim: UPDATE … WHERE id AND row_version AND status, one row or 409), so two
simultaneous requests never both book stock (SQLite has no row locks); open serial / IMEI are unique per tenant by partial
unique indexes (ext/models.RETURN_UNIT_OPEN_INDEXES)."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import date, datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

import main
from main import SKU, InventoryLot, Operation, Tenant, User, WarehouseLocation, WorkTask, current_user, db_session, require_roles, utcnow
from ext import grading as G
from ext.common import (FEE_CODES, as_dict, bad, charge, get_location, ledger, new_no, raise_exception, resolve_sku, stock_in,
                        stock_out_lot)
from ext.models import (BalanceTxn, Client, FeeEntry, GradeStandard, MediaChunk, Photo, PriceItem, PutawayTask, ReturnLine, ReturnOrder,
                        ReturnUnit, ReturnUnitEvent, WmsException, WorkOrder)

router = APIRouter(prefix="/api/v2", tags=["wms return units"])

STATUS_LABELS = {"received": "已登记", "inspecting": "初检中", "inspected": "已初检", "graded": "已分级", "dispositioned": "已定处置",
                 "awaiting_repair": "待维修（只换模块）", "released": "已放行", "battery_quarantine": "锂电隔离（流程已停）",
                 "cancelled": "已取消"}
CLOSED = ("released", "cancelled", "awaiting_repair")   # nothing left to do on the return (repair is its own order)
DISPOSITION_STATUS_LABELS = {"proposed": "已定（不需审批）", "awaiting_approval": "等客户审批", "approved": "客户已批准",
                             "rejected": "客户已拒绝", "done": "已执行"}
HR_OPS = {"receipt": "ret_receipt", "inspect": "ret_inspect", "grade": "ret_grade", "photo": "ret_photo", "video": "ret_video",
          "battery": "ret_battery", "destroy": "ret_destroy", "relabel": "ret_relabel", "repack": "ret_repack", "clean": "ret_clean",
          "test": "ret_test"}
# WMS fees per step (mode A). No 'test': the function test is CDW work (Dienstvertrag), invoiced by HR from ret_test →
# REP_TEST, never from the client's WMS prepaid balance (the same for repair / wipe / safety tests later).
FEES = {"inspect": "return_inspect", "grade": "return_grade", "photo": "return_photo", "video": "return_video",
        "battery": "battery_handling", "relabel": "return_relabel", "repack": "return_repack", "clean": "return_clean",
        "destroy": "destroy_unit"}
CORE_FEE_STEPS = ("inspect", "grade", "photo", "video")  # included in return_unit; charged per step only without a return_unit price
CORE_FEE_CODES = ("return_inspect", "return_grade", "return_photo", "return_video", "return_test")  # return_test: rows from before
STEP_LABELS = {"receive": "登记", "start": "开始初检", "inspect": "初检", "test": "功能测试", "grade": "分级", "disposition": "定处置",
               "approve": "客户批准", "reject": "客户拒绝", "relabel": "换标", "repack": "重新包装", "clean": "清洁", "evidence": "补充证据",
               "battery_stop": "锂电停止", "battery": "锂电判定", "release": "放行", "cancel": "取消", "legacy_inspect": "旧鉴定（按 SKU）"}
_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-/]{0,29}$")
STEP_OPS = {"inspect": "RET_INSPECT", "test": "REP_TEST", "grade": "RET_GRADE", "relabel": "RELABEL", "repack": "REPACK",
            "clean": "CLEAN", "battery": "BATT", "destroy": "DESTROY", "evidence": "RET_PHOTO", "create": "RET_RECEIPT"}
STEP_TASK_TYPES = {"test": "repair"}  # the function test is work of the package mapped to task type 'repair' (CDW), if any
PROCESSABLE = ("restock", "repack_relabel", "refurbish", "b_stock", "liquidation", "donation", "rtv", "return_to_client")
DATA_BLOCKED = ("restock", "repack_relabel", "b_stock", "liquidation", "donation", "rtv", "parts_harvest", "recycle")
BATTERY_DISPOSITIONS = ("recycle", "return_to_client", "rtv", "destroy", "quarantine")
KEEP_OR_RETURN = ("return_to_client", "quarantine")  # the goods stay held or go back to the owner: never sold, never new goods
MODE_B_TASK_TYPES = ("return_inspection", "repair", "destruction", "inspection")
BATTERY_SKILL = "BATTERY"
_IMEI = re.compile(r"^\d{14,17}$")
STAFF_FIELDS = ("received_by", "inspected_by", "tested_by", "graded_by", "dispositioned_by", "released_by", "battery_by",
                "created_by", "approved_by", "notes", "stock_location_id", "putaway_task_id", "processes_json", "evidence_json",
                "sop_revision_json", "status_before_quarantine", "dispositioned_by_id", "row_version")
TEST_UNMAPPED = "功能测试没有映射到维修工作包（默认 CDW 服务合同）：按退货的工作包记"

try:  # exception-centre labels
    from ext.monitor import CATEGORY_LABELS
    CATEGORY_LABELS.update({"return_approval": "退货处置待客户审批", "battery_quarantine": "锂电隔离",
                            "battery_location_missing": "锂电隔离位（系统自动建）", "return_serial_mismatch": "序列号 / IMEI 不一致",
                            "return_test_unmapped": "功能测试没有映射到维修工作包"})
except ImportError:  # pragma: no cover
    pass


def _json(text: Optional[str], default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def _minutes(value: Optional[float], since: Optional[datetime] = None) -> Optional[float]:
    if value is not None:
        return round(float(value), 1)
    if since is not None:
        spent = (utcnow() - main.as_utc(since)).total_seconds() / 60
        return round(spent, 1) if 0 <= spent <= 600 else None
    return None


# ── lookups ──────────────────────────────────────────────────────────────────

def _unit(db: Session, user: User, unit_id: str, *, lock: bool = False) -> ReturnUnit:
    stmt = select(ReturnUnit).where(ReturnUnit.tenant_id == user.tenant_id, (ReturnUnit.id == unit_id) | (ReturnUnit.unit_no == unit_id))
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "单件记录不存在")
    return row


def _parent_no(db: Session, unit: ReturnUnit) -> str:
    if unit.return_id:
        r = db.get(ReturnOrder, unit.return_id)
        return r.rma_no if r else ""
    if unit.work_order_id:
        wo = db.get(WorkOrder, unit.work_order_id)
        if wo:
            return wo.external_doc_no
    task = db.get(WorkTask, unit.task_id) if unit.task_id else None
    return task.external_ref if task else ""


def _standard(db: Session, unit: ReturnUnit) -> dict:
    row = db.get(GradeStandard, unit.grade_standard_id) if unit.grade_standard_id else None
    if row is None:
        row = G.resolve(db, unit.tenant_id, unit.client_code, unit.work_package_code)
    return G.content(row)


def _locked(unit: ReturnUnit) -> bool:
    return unit.lock_state in G.LOCKED


def unit_no() -> str:
    """Readable and unique per tenant (10 hex digits: no collision at tens of thousands of units a day)."""
    import uuid
    return f"RU-{utcnow():%y%m%d}-{uuid.uuid4().hex[:10].upper()}"


# ── trail, photos, HR events, fees ───────────────────────────────────────────

def _photo_sha(db: Session, photo: Photo) -> str:
    h = hashlib.sha256()
    if (photo.content_type or "").startswith("video/"):
        for (data,) in db.execute(select(MediaChunk.data).where(MediaChunk.photo_id == photo.id).order_by(MediaChunk.seq)).all():
            h.update(data or b"")
    else:
        h.update(photo.data or b"")
    return h.hexdigest()


def _event(db: Session, user: User, unit: ReturnUnit, step: str, detail: str, photos: Optional[list[dict]] = None, *,
           notes: str = "", staff_note: str = "") -> None:
    """detail = the structured result (labels, codes, references) that client accounts see; free text typed by staff goes
    to notes and staff / qualification text (employee numbers) to staff_note — both staff only."""
    sop = _json(unit.sop_revision_json, None) or {}
    db.add(ReturnUnitEvent(tenant_id=unit.tenant_id, unit_id=unit.id, step=step, actor_id=user.id,
                           actor_employee_no=user.employee_no or "", detail=detail[:4000], notes=(notes or "").strip()[:4000],
                           staff_note=(staff_note or "")[:2000], sop_revision_id=str(sop.get("id") or "")[:40],
                           photos_json=json.dumps(photos or [], ensure_ascii=False)))


def _claim(db: Session, unit: ReturnUnit) -> None:
    """Compare-and-set before a step changes the unit (and books stock): UPDATE … WHERE id AND row_version AND status, one
    row or 409. On PostgreSQL the row lock of _unit(lock=True) already serialises the requests; on SQLite (no row locks) this
    is what stops two simultaneous requests from both booking stock: the second UPDATE waits for the first commit and then
    matches no row. Call it right after loading the unit, before anything else is written."""
    seen = unit.row_version or 0
    res = db.execute(update(ReturnUnit).where(ReturnUnit.id == unit.id, func.coalesce(ReturnUnit.row_version, 0) == seen,
                                              ReturnUnit.status == unit.status)
                     .values(row_version=seen + 1).execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.rollback()
        bad(409, f"{unit.unit_no} 刚被另一个操作改过（同时提交了两次？）：请刷新后再看，不要重复提交")
    set_committed_value(unit, "row_version", seen + 1)


def _attach(db: Session, user: User, ref_type: str, ref_id: str, client_code: str, photo_ids: list[str],
            required: list[str]) -> list[dict]:
    """Bind the uploaded photos / videos to the record; every required kind must then be on the record (this call's
    photos or earlier ones), else 422 with the missing kinds in Chinese. Returns [{id, kind, sha256, size_bytes}]."""
    from ext.photos import LABELS, attach_photos
    rows = attach_photos(db, user, list(photo_ids or []), ref_type=ref_type, ref_id=ref_id, client_code=client_code) if photo_ids else []
    have = {r.kind for r in rows} | set(db.scalars(select(Photo.kind).where(Photo.tenant_id == user.tenant_id, Photo.ref_type == ref_type,
                                                                           Photo.ref_id == ref_id, Photo.status == "ready")).all())
    missing = [k for k in dict.fromkeys(required) if k not in have]
    if missing:
        bad(422, "这一步还缺照片：" + "、".join(LABELS.get(k, k) for k in missing) + "。先拍照上传，再提交（照片由服务端检查，按等级标准）")
    return [{"id": r.id, "kind": r.kind, "sha256": _photo_sha(db, r), "size_bytes": r.size_bytes} for r in rows]


def _kinds(db: Session, tenant_id: str, ref_type: str, ref_id: str) -> set[str]:
    return set(db.scalars(select(Photo.kind).where(Photo.tenant_id == tenant_id, Photo.ref_type == ref_type, Photo.ref_id == ref_id,
                                                   Photo.status == "ready")).all())


def work_event(db: Session, user: User, step: str, key: str, *, doc_ref: str, client_code: str) -> bool:
    """One HR work event (contract C1) for this step, at most once: ledger external_ref ext:ret:{key} is unique per tenant.
    No SKU (sku=None), qty 1; the outbox sends op / qty / work_ref and the employee number only."""
    ref = f"ext:ret:{key}"
    if db.scalar(select(Operation.id).where(Operation.tenant_id == user.tenant_id, Operation.external_ref == ref)):
        return False
    ledger(db, user, HR_OPS[step], None, 1, doc_ref=doc_ref, client_code=client_code, ref=ref)
    return True


def priced_per_return(db: Session, tenant_id: str, client_code: str) -> bool:
    """The client is priced per return (return_unit; the core steps are included, never charged per step on top): its own
    return_unit price decides; a client with its own core per-step prices and no own return_unit price is priced per
    step; otherwise the warehouse default decides (a default return_unit price → per return)."""
    if not client_code:
        return False

    def priced(code: str, codes: tuple[str, ...]) -> bool:
        return bool(db.scalar(select(PriceItem.id).where(PriceItem.tenant_id == tenant_id, PriceItem.client_code == code,
                                                         PriceItem.fee_code.in_(codes), PriceItem.active.is_(True),
                                                         PriceItem.price_minor > 0).limit(1)))
    if priced(client_code, ("return_unit",)):
        return True
    if priced(client_code, tuple(FEES[s] for s in CORE_FEE_STEPS)):
        return False
    return priced("", ("return_unit",))


def _fee(db: Session, user: User, unit: ReturnUnit, step: str) -> None:
    """Mode A only; nothing when the client has no price for the code (charge() posts nothing then). Steps without a WMS fee
    (the function test: CDW, invoiced by HR) charge nothing; the core steps charge nothing for a client priced per return."""
    if unit.mode != "A" or not unit.client_code or step not in FEES:
        return
    if step in CORE_FEE_STEPS and priced_per_return(db, user.tenant_id, unit.client_code):
        return
    charge(db, user.tenant_id, unit.client_code, FEES[step], 1, dedupe_key=f"ret-fee:{unit.id}:{step}", ref_type="return_unit",
           ref_id=unit.id, ref_no=unit.unit_no, actor_id=user.id)


def _reverse_fees(db: Session, user: User, unit: ReturnUnit) -> list[str]:
    """Cancelled unit (registered by mistake): every posted per-step fee of the unit gets a credit (negative entry, same
    code, refunded to the prepaid balance), so the client never pays for a unit that was not one. Returns the codes."""
    rows = db.scalars(select(FeeEntry).where(FeeEntry.tenant_id == user.tenant_id, FeeEntry.ref_type == "return_unit",
                                             FeeEntry.ref_id == unit.id, FeeEntry.status == "posted", FeeEntry.amount_minor > 0,
                                             FeeEntry.dedupe_key.like(f"ret-fee:{unit.id}:%"))).all()
    done = []
    for fee in rows:
        key = f"ret-fee-credit:{fee.id}"
        if db.scalar(select(FeeEntry.id).where(FeeEntry.tenant_id == user.tenant_id, FeeEntry.dedupe_key == key)):
            continue
        db.add(FeeEntry(tenant_id=user.tenant_id, client_code=fee.client_code, fee_code=fee.fee_code, ref_type="return_unit",
                        ref_id=unit.id, ref_no=unit.unit_no, quantity=-fee.quantity, unit_price_minor=fee.unit_price_minor,
                        amount_minor=-fee.amount_minor, currency=fee.currency, occurred_on=utcnow().date(), dedupe_key=key,
                        note=f"冲销：单件 {unit.unit_no} 已取消（登记错误），{FEE_CODES.get(fee.fee_code, fee.fee_code)}退回"[:300]))
        client = db.scalar(select(Client).where(Client.tenant_id == user.tenant_id, Client.code == fee.client_code).with_for_update())
        if client is not None:
            client.balance_minor += fee.amount_minor
            db.add(BalanceTxn(tenant_id=user.tenant_id, client_code=fee.client_code, kind="fee_void", amount_minor=fee.amount_minor,
                              balance_after_minor=client.balance_minor, ref=f"credit {fee.fee_code}:{unit.unit_no}"[:200],
                              created_by=user.id))
        done.append(fee.fee_code)
    return done


def _done(db: Session, user: User, unit: ReturnUnit, step: str) -> None:
    """A step done: HR work event + fee (both once per unit and step)."""
    work_event(db, user, step, f"{unit.id}:{step}", doc_ref=unit.unit_no, client_code=unit.client_code)
    _fee(db, user, unit, step)


def _evidence_steps(db: Session, user: User, unit: ReturnUnit, cont: dict) -> list[str]:
    """After photos were added: the unit's standard photo set (the inspection set) complete → ret_photo / return_photo
    once; an unboxing video on the unit → ret_video / return_video once."""
    ev = _json(unit.evidence_json, {})
    have = _kinds(db, unit.tenant_id, "return_unit", unit.id)
    done = []
    need = _inspect_set(cont, unit, video=False)
    if unit.inspected_at and need and not ev.get("photo_set_complete") and all(k in have for k in need):
        ev["photo_set_complete"] = True
        _done(db, user, unit, "photo")
        done.append("photo")
    if "unbox_video" in have and not ev.get("video"):
        ev["video"] = True
        _done(db, user, unit, "video")
        done.append("video")
    unit.evidence_json = json.dumps(ev)
    return done


def _inspect_set(cont: dict, unit: ReturnUnit, *, video: bool = True) -> list[str]:
    need = G.required(cont, "inspect")
    if unit.serial_no or unit.imei:
        need += G.required(cont, "inspect_if_serial")
    if unit.has_defect:
        need += G.required(cont, "inspect_if_defect")
    if video and G.video_required(cont, use_state=unit.use_state, value_minor=unit.declared_value_minor):
        need.append("unbox_video")
    return list(dict.fromkeys(need))


# ── gates (P0-4 rules: qualification, AÜG separation) ────────────────────────

def _package_op_skills(db: Session, tenant_id: str, package: str, op: str) -> bool:
    from ext import hrsync
    snap = hrsync.snapshot_payload(hrsync.current_snapshot(db, tenant_id))
    pkg = next((p for p in snap.get("work_packages") or [] if isinstance(p, dict)
                and str(p.get("package_no") or "").strip().upper() == package.strip().upper()), None)
    return bool(pkg and (pkg.get("operation_skills") or {}).get(op))


def _step_mapping(db: Session, unit: ReturnUnit, step: str):
    task_type = STEP_TASK_TYPES.get(step)
    if not task_type:
        return None
    from ext.workorders import resolve_mapping
    wo = db.get(WorkOrder, unit.work_order_id) if unit.work_order_id else None
    m = resolve_mapping(db, unit.tenant_id, wo.external_system_id if wo else None, wo.external_doc_type if wo else "",
                        unit.client_code, task_type)
    return m if m is not None and m.task_type == task_type else None


def gate_step(db: Session, user: User, unit: ReturnUnit, step: str) -> None:
    """Worker accounts only (admins are supervisors, clients cannot do steps). Raises 403 with the reason (logged by hrsync).
    A unit of a cancelled or completed task (mode B) takes no more work (409), except battery handling."""
    if unit.task_id and step != "battery":
        task = db.get(WorkTask, unit.task_id)
        if task is not None and task.status == "cancelled":
            bad(409, f"{unit.unit_no} 所属的作业任务已取消（仓库方撤单）：不再作业；已做的结果保留。需要继续做的请调度员核对工单")
        if task is not None and task.status == "completed":
            bad(409, f"{unit.unit_no} 所属的作业任务已完成：不再作业（任务完成前每件都要处理完）。还要处理的请调度员核对工单")
    if user.role != "worker":
        return
    from ext import hrsync
    ctx = "complete" if step == "release" or step == "destroy" else "receive" if step == "create" else "inspect"
    ref_no = _parent_no(db, unit)
    m = _step_mapping(db, unit, step)
    if m is not None:  # a step that belongs to another work package (function test → CDW repair / test package)
        hrsync.require_gate(db, user, user.employee_no, m.work_package_code, m.task_type, context=f"return_{ctx}", ref_no=ref_no,
                            ref_type="return_unit", ref_id=unit.id, operation_code=STEP_OPS.get(step) or m.operation_code or None,
                            work_order_id=unit.work_order_id, client_code=unit.client_code)
        return
    if unit.return_id:
        row = db.get(ReturnOrder, unit.return_id)
        if row is not None:
            hrsync.gate_return(db, user, row, ctx)
    elif unit.task_id:
        task = db.get(WorkTask, unit.task_id)
        if task is not None and hrsync.task_scope(task)["work_package_code"]:
            hrsync._gate_task_as(db, user, task, user.employee_no, f"return_{ctx}")
    op = STEP_OPS.get(step)
    if unit.work_package_code and op and _package_op_skills(db, user.tenant_id, unit.work_package_code, op):
        hrsync.require_gate(db, user, user.employee_no, unit.work_package_code, "return_inspection", context=f"return_{ctx}",
                            ref_no=ref_no, ref_type="return_unit", ref_id=unit.id, operation_code=op,
                            work_order_id=unit.work_order_id, client_code=unit.client_code)


def _gate_parent(db: Session, user: User, parent: Any, kind: str) -> None:
    """Registration / parcel photos: the receive gate of the return (mode A) or the task (mode B)."""
    if user.role != "worker":
        return
    from ext import hrsync
    if kind == "return":
        hrsync.gate_return(db, user, parent, "receive")
    elif hrsync.task_scope(parent)["work_package_code"]:
        hrsync._gate_task_as(db, user, parent, user.employee_no, "return_receive")


def battery_gate(db: Session, user: User, unit: ReturnUnit) -> str:
    """Handling a battery-quarantined unit: the package gate first (AÜG, placement), then the HR snapshot must show a valid
    BATTERY assessment for the worker's employee number (the gate cannot require one skill per action). Admin accounts are
    supervisors and are not gated; the trail says so. Returns the note for the trail."""
    if user.role != "worker":
        return "管理员账号记录（不过资质门禁）：处理的人必须持 ADR 1.3 培训"
    gate_step(db, user, unit, "battery")
    return _battery_skill(db, user, unit)


def battery_unit(unit: ReturnUnit) -> bool:
    """In battery quarantine, or packed as dangerous goods (battery_handled; a packed unit keeps its damaged / swollen state):
    handling it needs the BATTERY qualification."""
    return unit.status == "battery_quarantine" or bool(unit.battery_handled) or unit.battery_state in G.BATTERY_STOP


def battery_step_gate(db: Session, user: User, unit: ReturnUnit) -> str:
    """process / evidence / release of a battery unit (ADR 1.3: everyone who prepares or hands over the consignment is
    trained): worker accounts need the BATTERY assessment on top of the step's own gate. '' for other units; the trail note
    (staff only) otherwise."""
    if not battery_unit(unit):
        return ""
    if user.role != "worker":
        return "管理员账号记录（不过资质门禁）：锂电件由持 ADR 1.3 培训的人交接"
    return _battery_skill(db, user, unit)


def _battery_skill(db: Session, user: User, unit: ReturnUnit) -> str:
    """The HR snapshot shows a valid BATTERY assessment for the worker's employee number, else 403 (logged)."""
    from ext import hrsync
    tenant = db.get(Tenant, user.tenant_id)
    status = hrsync.snapshot_status(db, tenant)
    emp = (user.employee_no or "").strip()
    msg = ""
    if not status["gate_active"]:
        msg = ("本仓还没对接 HR，系统核对不了锂电池资质（BATTERY）：锂电隔离件请由管理员安排持 ADR 1.3 培训的人处理，"
               "并用管理员账号记录")
    elif status["stale"]:
        msg = "HR 资质快照过期，核对不了锂电池资质（BATTERY）：请管理员在「HR 下发 / 资质门禁」点「立即同步」后再处理"
    elif not emp:
        msg = "这个账号没有工号：锂电隔离件只能由持「锂电池处理」（BATTERY）评定的人处理"
    else:
        snap = hrsync.snapshot_payload(hrsync.current_snapshot(db, user.tenant_id))
        q = (snap.get("qualifications") or {}).get(emp)
        if not isinstance(q, dict):
            msg = f"工号 {emp} 不在 HR 下发的本仓人员名单里：锂电隔离件只能由持「锂电池处理」（BATTERY）评定的人处理"
        else:
            level = int((q.get("skills") or {}).get(BATTERY_SKILL) or 0)
            until = (q.get("skills_valid_until") or {}).get(BATTERY_SKILL)
            ends = None
            try:
                ends = date.fromisoformat(str(until)[:10]) if until else None
            except ValueError:
                ends = None
            if level < 1:
                msg = (f"工号 {emp} 没有「锂电池处理」（BATTERY，ADR 1.3 培训）的有效评定：锂电隔离件只能由持证的人判定和包装，"
                       "请换人，或请 HR 补评定和证书")
            elif ends and ends < hrsync.local_day():
                msg = f"工号 {emp} 的「锂电池处理」（BATTERY）评定已在 {ends:%d.%m.%Y} 到期：请 HR 安排复训后重新评定"
    if msg:
        result = {"employee_no": emp, "work_package_code": unit.work_package_code or None, "reason": "skill_missing", "message": msg}
        hrsync.log_refusal(db, user.tenant_id, result, context="return_inspect", ref_no=_parent_no(db, unit), ref_type="return_unit",
                           ref_id=unit.id, actor_id=user.id, work_order_id=unit.work_order_id, client_code=unit.client_code)
        db.commit()
        raise HTTPException(403, msg)
    return f"锂电池资质已核对（工号 {emp}，BATTERY）"


# ── stock (mode A) ───────────────────────────────────────────────────────────

def _quarantine_location(db: Session, tenant_id: str) -> WarehouseLocation:
    loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id, WarehouseLocation.zone_type == "quarantine",
                                                    WarehouseLocation.active.is_(True), WarehouseLocation.frozen.is_not(True),
                                                    ~func.upper(WarehouseLocation.code).like("BATT%"))
                    .order_by(WarehouseLocation.priority.desc(), WarehouseLocation.code))
    if loc is None:
        bad(409, "没有可用的隔离位（库位类型 quarantine，代码不以 BATT 开头）：请管理员先建一个")
    return loc


def battery_location(db: Session, user: User) -> WarehouseLocation:
    """The battery quarantine location: an active quarantine location whose code starts with BATT. When there is none the
    system creates BATT-Q01 (named so the site renames it to the real fire-safe spot) and raises a warning."""
    loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id, WarehouseLocation.zone_type == "quarantine",
                                                    WarehouseLocation.active.is_(True), WarehouseLocation.frozen.is_not(True),
                                                    func.upper(WarehouseLocation.code).like("BATT%"))
                    .order_by(WarehouseLocation.priority.desc(), WarehouseLocation.code))
    if loc is not None:
        return loc
    code = "BATT-Q01"
    if db.scalar(select(WarehouseLocation.id).where(WarehouseLocation.tenant_id == user.tenant_id, func.upper(WarehouseLocation.code) == code)):
        code = f"BATT-Q-{new_no('X')[-6:]}"
    loc = WarehouseLocation(tenant_id=user.tenant_id, code=code, name="锂电隔离位（系统自动建，请按现场实际位置改名）",
                            zone_type="quarantine", priority=10, capacity_units=0, active=True, allow_mixed_sku=True, frozen=False)
    db.add(loc)
    db.flush()
    raise_exception(db, user.tenant_id, "battery_location_missing",
                    f"没有锂电隔离位，系统自动建了 {code}：请按现场实际（防火、和其他货分开存放）核对位置和名称；"
                    "以后库位代码以 BATT 开头的隔离位都当锂电隔离位用", dedupe_key=f"battery-location:{loc.id}",
                    ref_type="location", ref_id=loc.id, ref_no=code, severity="warning")
    return loc


def _unbook(db: Session, user: User, unit: ReturnUnit, note: str) -> None:
    """Take the unit's hold / damaged booking out of stock (it leaves, or is booked again elsewhere)."""
    if unit.mode != "A" or unit.stock_state not in ("hold", "damaged") or not unit.sku_id:
        return
    sku = db.get(SKU, unit.sku_id)
    lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id, InventoryLot.sku_id == unit.sku_id,
                                               InventoryLot.location_id == unit.stock_location_id,
                                               InventoryLot.lot_code == unit.stock_lot_code).with_for_update())
    if sku is None or lot is None or lot.quantity - lot.reserved_qty < 1:
        bad(409, f"{unit.unit_no} 在隔离位上的库存已被改动（可能在库存里手工处理过）：请管理员核对库存后再操作")
    stock_out_lot(db, user, sku, lot, 1, action="return_out", doc_ref=unit.unit_no, notes=note[:500], to_hr=False)
    unit.stock_state, unit.stock_location_id, unit.stock_lot_code = "", None, ""


def _book_hold(db: Session, user: User, unit: ReturnUnit, reason: str, *, battery: bool = False) -> None:
    """Book the unit on hold (sellable grade) or damaged in a quarantine location; lot = unit number."""
    if unit.mode != "A" or not unit.sku_id:
        return
    loc = battery_location(db, user) if battery else _quarantine_location(db, user.tenant_id)
    status = "damaged" if battery or unit.grade_sellable is False or unit.grade in G.NEVER_SELLABLE_GRADES else "hold"
    # same place and status on its own lot: only the reason changes (a quick-QC legacy unit on the shared lot 退货单号-等级 is
    # booked on its own lot instead, so the other pieces keep their reason)
    if (unit.stock_state in ("hold", "damaged") and unit.stock_location_id == loc.id and unit.stock_state == status
            and unit.stock_lot_code == unit.unit_no):
        lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id, InventoryLot.sku_id == unit.sku_id,
                                                   InventoryLot.location_id == loc.id, InventoryLot.lot_code == unit.stock_lot_code))
        if lot is not None and lot.hold_reason != reason[:240]:  # same place, new reason (e.g. quarantine → B-stock channel)
            lot.hold_reason = reason[:240]
        return
    _unbook(db, user, unit, f"改放 {loc.code}")
    sku = db.get(SKU, unit.sku_id)
    lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id, InventoryLot.sku_id == sku.id,
                                               InventoryLot.location_id == loc.id, InventoryLot.lot_code == unit.unit_no))
    if lot is not None and lot.stock_status != status and lot.quantity == 0:
        lot.stock_status, lot.hold_reason = status, reason[:240]
    stock_in(db, user, sku, loc, 1, lot_code=unit.unit_no, action="return", doc_ref=_parent_no(db, unit), status=status,
             hold_reason=reason[:240], notes=f"{unit.unit_no} {reason}"[:500], to_hr=False)
    unit.stock_state, unit.stock_location_id, unit.stock_lot_code = status, loc.id, unit.unit_no


def _book_available(db: Session, user: User, unit: ReturnUnit, location_code: str) -> None:
    """Sellable stock under the same SKU: returns location + putaway task (as the old inspect did)."""
    from ext.inbound import _first_location, suggest_putaway
    if unit.mode != "A":
        return
    if not unit.sku_id:
        bad(409, f"{unit.unit_no} 没有对应的 SKU 主数据，不能上架")
    ret = db.get(ReturnOrder, unit.return_id)
    _unbook(db, user, unit, "放行上架")
    loc = get_location(db, user.tenant_id, location_code, {"returns"}) if location_code else _first_location(db, user.tenant_id, "returns")
    sku = db.get(SKU, unit.sku_id)
    lot = f"{ret.rma_no}-{unit.grade}"
    stock_in(db, user, sku, loc, 1, lot_code=lot, action="return", doc_ref=ret.rma_no, notes=f"grade {unit.grade} · {unit.unit_no}",
             to_hr=False)
    target = suggest_putaway(db, user.tenant_id, sku, 1)
    task = PutawayTask(tenant_id=user.tenant_id, source_type="return", source_id=ret.id, source_no=ret.rma_no, sku_id=sku.id, lot_code=lot,
                       quantity=1, from_location_id=loc.id, suggested_location_id=target.id if target else None)
    db.add(task)
    db.flush()
    unit.stock_state, unit.stock_location_id, unit.stock_lot_code, unit.putaway_task_id = "available", loc.id, lot, task.id


def _hold_reason(unit: ReturnUnit) -> str:
    """The lot's hold reason. B-stock names its channel (「B 品 / 开封品：渠道 open_box · 单件号」): it is held apart from the
    original SKU's new goods, normal outbound allocation never picks it, it is sold through that channel only."""
    if unit.disposition == "b_stock":
        channel = (unit.channel if unit.use_state != "sealed" else "") or "b_stock"
        return f"B 品 / {G.USE_STATE_SHORT.get(unit.use_state, 'B 品')}：渠道 {channel} · {unit.unit_no}"
    return f"退货 {G.DISPOSITIONS.get(unit.disposition, unit.disposition)} · {unit.unit_no}"


BATTERY_DATA_HINT = "有数据的只能退回货主、销毁（客户审批）或隔离待定；锂电隔离件不开机、不擦除"


def _data_problem(unit: ReturnUnit, cont: dict, *, battery: bool = False) -> str:
    """'' when the unit may leave for resale / a third party as far as device contents go, else why not (Chinese).
    battery: a damaged / swollen-battery unit — it is never inspected, tested or wiped in quarantine (no power-on), so the
    text points to the battery judgement, where the BATTERY holder records category and data state (_battery_data)."""
    state = unit.data_state or ""
    if state == "sealed_no_data" and unit.use_state != "sealed":
        return ("数据状态记的是「未开封，没有个人数据」，但这件已不是未开封：请"
                + ("在「锂电判定」里" if battery else "") + "重新判断数据（没有存储 / 待擦除）")
    if state in G.DATA_CLEARED:
        return ""
    if state == "pending_wipe":
        if battery:
            return ("设备里可能还有个人数据（待擦除）：存储介质已销毁（有证书）的，在「锂电判定」里记「存储已销毁」并填证书号；"
                    + BATTERY_DATA_HINT)
        return "设备里可能还有个人数据（待擦除）：先擦除并在功能测试里录入证书号（已擦除 / 存储已销毁）"
    if G.has_storage(cont, unit.category, unit.imei):
        what = G.CATEGORIES.get(unit.category, "") or ("有 IMEI 的设备" if unit.imei else "品类没选，按有存储的设备处理")
        if battery:
            return (f"这件是有存储的设备（{what}），还没判断数据：在「锂电判定」里选" + ("" if unit.category else "品类和")
                    + "数据状态（没有存储 / 待擦除；存储已销毁的填证书号）；" + BATTERY_DATA_HINT)
        return (f"这件是有存储的设备（{what}），还没判断数据：先判断有没有存储（初检选「没有存储」或「待擦除」），"
                "有数据的擦除并录入证书号")
    return ""


def _reset_approval(unit: ReturnUnit) -> None:
    """A new disposition never inherits the approval of another one."""
    unit.approver_name = unit.approval_reason = unit.waste_decision = unit.approved_by = ""
    unit.approval_ref = unit.espr_exemption = ""
    unit.approved_at = None


def _lock_problem(unit: ReturnUnit, cont: dict, disposition: str) -> str:
    """Locked devices are never sold, liquidated or donated; lock 'unknown' blocks the same for lockable categories."""
    if disposition not in G.LOCK_CHECK_DISPOSITIONS:
        return ""
    if _locked(unit):
        return (f"设备有{G.LOCK_STATES[unit.lock_state]}：锁着的设备不能卖、清货也不能捐，"
                "请选退回货主、退供应商、拆件或回收")
    if unit.lock_state in ("unknown", "") and G.lock_check_needed(cont, unit.category, unit.imei, unit.use_state):
        return (f"先查锁（激活锁 / FRP / MDM / 黑名单）：这件的锁状态是「未查」，在初检或功能测试里记下锁状态后，"
                f"才能「{G.DISPOSITIONS[disposition]}」")
    return ""


def _disposition_problem(unit: ReturnUnit, cont: dict, disposition: str, *, battery: bool = False) -> tuple[int, str]:
    """(HTTP status, Chinese reason) when this disposition is not allowed for the unit now, else (0, '')."""
    if disposition not in G.DISPOSITIONS:
        return 422, "处置不认识：" + disposition
    label = G.DISPOSITIONS[disposition]
    if battery:
        if disposition not in BATTERY_DISPOSITIONS:
            return 409, "锂电隔离件只能：" + "、".join(G.DISPOSITIONS[d] for d in BATTERY_DISPOSITIONS)
    elif unit.legacy and disposition in KEEP_OR_RETURN:
        pass  # quick QC graded A–D without the standard's grades: keeping or returning the goods to the owner is always open
    else:
        gdef = G.grade_def(cont, unit.grade) or {}
        allowed = gdef.get("allowed_dispositions") or []
        if disposition not in allowed:
            return 409, (f"等级「{unit.grade_label or unit.grade}」按标准不能选「{label}」：可选 "
                         + "、".join(G.DISPOSITIONS.get(d, d) for d in allowed))
        if disposition in G.SELLABLE_DISPOSITIONS and (not unit.grade_sellable or unit.grade in G.NEVER_SELLABLE_GRADES):
            return 409, f"等级 {unit.grade} 不可售：C / D 永远不能重新上架或当可售品卖"
        lock = _lock_problem(unit, cont, disposition)
        if lock:
            return 409, lock
        if disposition in G.NEW_GOODS_DISPOSITIONS and not G.sold_as_new_ok(cont, unit.use_state):
            channel = G.channel_for(cont, unit.use_state)
            why = (f"按等级标准未开封的走「{channel.get('label') or channel.get('channel')}」渠道，不是新品渠道"
                   if unit.use_state == "sealed" else
                   f"「{G.USE_STATES.get(unit.use_state, unit.use_state or '未初检')}」的不能回原 SKU 当新品上架（UWG：开封、用过、翻新的不是新货）")
            hint = ("请选「B 品（开封品 / 二手渠道）」（b_stock）：按渠道 "
                    f"{(channel.get('channel') if unit.use_state != 'sealed' else '') or 'b_stock'} 单独存放（库存冻结），正常出库不会拣到")
            if "b_stock" not in allowed:
                hint += "；这个等级按标准不能选 B 品，请选别的处置，或请管理员在等级标准里加上"
            return 409, f"{why}：{hint}"
    if disposition in DATA_BLOCKED:  # battery dispositions included (recycle / rtv)
        problem = _data_problem(unit, cont, battery=battery)
        if problem:
            return 409, f"{problem}；之后才能「{label}」"
    return 0, ""


def _blocked_decision(unit: ReturnUnit, cont: dict) -> bool:
    """An approved disposition that can no longer be executed (a rule that applies now refuses it at release): it may be
    regraded / decided again; its approval is dropped (a new decision never rides on the old approval)."""
    if unit.status != "dispositioned" or unit.disposition_status != "approved":
        return False
    status, _ = _disposition_problem(unit, cont, unit.disposition, battery=unit.battery_state in G.BATTERY_STOP)
    return bool(status) or bool(_espr_problem(unit, unit.waste_decision, unit.espr_exemption))


def _quarantine_pending(unit: ReturnUnit) -> bool:
    """隔离待定 (mode A): quarantine released, the unit's stock still held in quarantine for the client's next instruction. It
    can be inspected, graded and decided again (B-stock, return to client …) — the way out of quarantine, since release-hold
    refuses every returns lot that is not sealed restock stock (UWG). Battery units stay with the battery rules."""
    return (unit.mode == "A" and unit.status == "released" and unit.disposition == "quarantine"
            and unit.stock_state in ("hold", "damaged") and unit.battery_state not in G.BATTERY_STOP)


def _battery_stop_guard(unit: ReturnUnit) -> None:
    """A damaged / swollen battery is handled only in the battery judgement (BATTERY-qualified, ADR 1.3): grading or a
    normal disposition would take the unit out of the battery rules (e.g. restock a swollen device)."""
    if unit.battery_state in G.BATTERY_STOP:
        bad(409, f"{unit.unit_no} 的电池{G.BATTERY_STATES[unit.battery_state][2:]}：只能由持锂电池资质（BATTERY）的人在「锂电判定」里处理，"
                 "不能再分级或改成普通处置")


def _ask_approval(db: Session, user: User, unit: ReturnUnit, message: str) -> None:
    """Open the approval item in the exception centre; a second request for the same unit (after a rejection or a new
    decision) opens the resolved item again so it is not missed."""
    row = raise_exception(db, user.tenant_id, "return_approval", message, dedupe_key=f"ret-approval:{unit.id}", ref_type="return_unit",
                          ref_id=unit.id, ref_no=unit.unit_no, client_code=unit.client_code, needs_client=bool(unit.client_code))
    if row.status != "open":
        row.status, row.message, row.resolution, row.resolved_by, row.resolved_at = "open", message[:4000], "", "", None


def _data_note(unit: ReturnUnit, cont: dict, disposition: str) -> str:
    """return_to_client with device contents on it: allowed (the data belongs to the client), noted in the trail."""
    if disposition != "return_to_client":
        return ""
    problem = _data_problem(unit, cont)
    if not problem:
        return ""
    state = G.DATA_STATES.get(unit.data_state, "") or "未判断"
    return f"设备可能还有数据（{state}）：数据属于货主，原样退回货主，我方不读取、不复制"


def _espr_problem(unit: ReturnUnit, waste_decision: str, exemption: str) -> str:
    """Destroying apparel / footwear judged a product needs an ESPR Art. 25 ground from the fixed list."""
    if unit.disposition != "destroy" or waste_decision != "product" or unit.category not in G.ESPR_CATEGORIES:
        return ""
    if exemption in G.ESPR_EXEMPTIONS:
        return ""
    return ("服装、鞋类：大型企业受 ESPR 销毁禁令约束（例外要写明依据），请先核对：判定为产品又要销毁，要选例外依据（espr_exemption："
            + "、".join(f"{k} {v}" for k, v in G.ESPR_EXEMPTIONS.items()) + "），否则请改为捐赠、清货或回收")


REASON_CODES = {"battery_damaged": "电池损坏", "battery_swollen": "电池鼓包", "function_fail": "功能测试不通过", "locked": "设备有锁",
                "defect": "有缺陷", "grade_not_sellable": "等级不可售", "other": "其他"}


def reason_code(unit: ReturnUnit) -> str:
    """A structured reason for the proposed disposition, from the unit's recorded state (never the free-text reason)."""
    if unit.battery_state in G.BATTERY_STOP:
        return f"battery_{unit.battery_state}"
    if unit.function_result == "fail":
        return "function_fail"
    if _locked(unit):
        return "locked"
    if unit.has_defect:
        return "defect"
    if unit.grade_sellable is False or unit.grade in G.NEVER_SELLABLE_GRADES:
        return "grade_not_sellable"
    return "other"


def _fault_code(unit: ReturnUnit) -> str:
    code = (unit.fault_code or "").strip()
    return code if _CODE.match(code) else ""


def reason_summary(unit: ReturnUnit) -> str:
    """Approval item / trail text of the reason: code label (+ fault code); the free text stays on the unit in the WMS."""
    code = reason_code(unit)
    fault = _fault_code(unit)
    return (REASON_CODES[code] + (f"（故障代码 {fault}）" if fault else "")
            + ("；原因全文见 WMS 单件记录" if unit.disposition_reason else ""))


def approval_payload(db: Session, unit: ReturnUnit) -> dict:
    """Webhook return.destroy_approval_needed: reason code only (no free text, no serial, no staff data)."""
    code = reason_code(unit)
    return {"unit_no": unit.unit_no, "return_no": _parent_no(db, unit), "sku": unit.sku, "grade": unit.grade,
            "disposition": unit.disposition, "reason_code": code, "reason_label": REASON_CODES[code], "fault_code": _fault_code(unit)}


def _join_notes(*parts: Optional[str]) -> str:
    return "；".join(p.strip() for p in parts if p and p.strip())


# ── output ───────────────────────────────────────────────────────────────────

def unit_dict(db: Session, unit: ReturnUnit, *, for_client: bool = False, detail: bool = False) -> dict:
    d = as_dict(unit)
    for raw in ("sop_revision_json", "processes_json", "evidence_json"):
        d.pop(raw, None)
    d.update(status_label=STATUS_LABELS.get(unit.status, unit.status),
             disposition_label=G.DISPOSITIONS.get(unit.disposition, unit.disposition),
             disposition_status_label=DISPOSITION_STATUS_LABELS.get(unit.disposition_status, unit.disposition_status),
             use_state_label=G.USE_STATES.get(unit.use_state, unit.use_state),
             lock_state_label=G.LOCK_STATES.get(unit.lock_state, unit.lock_state),
             function_result_label=G.FUNCTION_RESULTS.get(unit.function_result, unit.function_result),
             battery_state_label=G.BATTERY_STATES.get(unit.battery_state, unit.battery_state),
             data_state_label=G.DATA_STATES.get(unit.data_state, unit.data_state),
             espr_exemption_label=G.ESPR_EXEMPTIONS.get(unit.espr_exemption, unit.espr_exemption),
             sop_revision=_json(unit.sop_revision_json, None), processes=_json(unit.processes_json, {}),
             evidence=_json(unit.evidence_json, {}), parent_no=_parent_no(db, unit), open=unit.status not in CLOSED,
             parcel_received_at=_iso(parcel_received_at(db, unit)), battery_unit=battery_unit(unit))
    if for_client:
        for f in STAFF_FIELDS:
            d.pop(f, None)
        d["processes"] = {k: {"at": v.get("at")} for k, v in d["processes"].items()}
    if detail:
        from ext.photos import client_may_see_kind, photo_list
        events = db.scalars(select(ReturnUnitEvent).where(ReturnUnitEvent.unit_id == unit.id).order_by(ReturnUnitEvent.created_at,
                                                                                                         ReturnUnitEvent.id)).all()
        # client accounts: the step label and the structured result only (no free text, no staff / qualification text)
        d["events"] = [{"step": e.step, "step_label": STEP_LABELS.get(e.step, e.step),
                        "at": e.created_at.isoformat() if e.created_at else None, "detail": e.detail,
                        "photos": _json(e.photos_json, []),
                        **({} if for_client else {"notes": e.notes or "", "staff_note": e.staff_note or "",
                                                  "sop_revision_id": e.sop_revision_id or "",
                                                  "actor_employee_no": e.actor_employee_no, "actor_id": e.actor_id})} for e in events]
        photos = photo_list(db, "return_unit", unit.id)
        if for_client:  # label photos (name / address of the end customer) are not served to clients unless their standard allows it
            photos = [p for p in photos if client_may_see_kind(db, unit.tenant_id, unit.client_code, p["kind"])]
        d["photos"] = photos
    return d


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def parcel_received_at(db: Session, unit: ReturnUnit) -> Optional[datetime]:
    """When the parcel arrived (audit sample): mode A the return's received_at; mode B the task start (task_start work
    event), else the first parcel photo on the task."""
    if unit.return_id:
        ret = db.get(ReturnOrder, unit.return_id)
        return ret.received_at if ret is not None else None
    if not unit.task_id:
        return None
    cache = db.info.setdefault("parcel_received_at", {})  # per request: a list of many units of one task asks once
    if unit.task_id in cache:
        return cache[unit.task_id]
    task = db.get(WorkTask, unit.task_id)
    found = None
    if task is not None:
        found = db.scalar(select(func.min(Operation.occurred_at)).where(Operation.tenant_id == unit.tenant_id, Operation.action == "task_start",
                                                                        Operation.doc_ref == task.external_ref))
        if found is None:
            found = db.scalar(select(func.min(Photo.created_at)).where(Photo.tenant_id == unit.tenant_id, Photo.ref_type == "task",
                                                                       Photo.ref_id == task.id))
    cache[unit.task_id] = found
    return found


def _done_response(db: Session, unit: ReturnUnit, user: User, **extra) -> dict:
    return {**unit_dict(db, unit, for_client=user.role == "client"), **extra}


# ── register units ───────────────────────────────────────────────────────────

class SerialIn(BaseModel):
    serial_no: str = Field(default="", max_length=120)
    imei: str = Field(default="", max_length=40)


class UnitsIn(BaseModel):
    return_id: str = Field(default="", max_length=36)
    task_id: str = Field(default="", max_length=36)
    work_order_id: str = Field(default="", max_length=36)
    sku: str = Field(default="", max_length=160)
    serials: list[SerialIn] = Field(default_factory=list, max_length=500)
    quantity: int = Field(default=0, ge=0, le=500)
    category: str = Field(default="", max_length=40)
    return_reason: str = Field(default="", max_length=60)
    declared_value_minor: Optional[int] = Field(default=None, ge=0, le=100_000_000)
    platform_disposition_code: str = Field(default="", max_length=60)
    photo_ids: list[str] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=1000)


def _clean_serial(s: SerialIn) -> tuple[str, str]:
    serial, imei = s.serial_no.strip().upper(), re.sub(r"\s", "", s.imei)
    if imei and not _IMEI.match(imei):
        bad(422, f"IMEI {imei} 不对：应是 15 位数字（扫手机盒或铭牌上的条码）")
    if not serial and not imei:
        bad(422, "每一件要扫序列号或 IMEI；没有序列号的按数量登记")
    return serial, imei


def _check_duplicate(db: Session, tenant_id: str, code: str, exclude_id: str = "") -> None:
    """A device that is still in process here cannot be registered twice (a released one may come back as a new return)."""
    stmt = select(ReturnUnit).where(ReturnUnit.tenant_id == tenant_id, ReturnUnit.status.not_in(("released", "cancelled")),
                                    (ReturnUnit.serial_no == code) | (ReturnUnit.imei == code))
    if exclude_id:
        stmt = stmt.where(ReturnUnit.id != exclude_id)
    other = db.scalar(stmt.limit(1))
    if other is not None:
        bad(409, f"{code} 已登记为 {other.unit_no}（{STATUS_LABELS.get(other.status, other.status)}）：同一台设备不能登记两次")


def _flush_unique(db: Session, code: str) -> None:
    """Flush a new / changed serial or IMEI: the partial unique indexes catch two registrations of one device at the same
    moment (the check above cannot: both requests pass it before either commits)."""
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        text = str(getattr(exc, "orig", exc))
        if "serial_no" in text or "imei" in text or "uq_wms_return_unit_open" in text:
            bad(409, f"这个序列号已经有一件在处理（{code}）：同一台设备不能同时登记两次，请刷新后核对")
        raise


def _resolve_parent(db: Session, user: User, body_return_id: str, body_task_id: str, body_wo_id: str) -> tuple[str, Any, Optional[WorkOrder]]:
    """→ ('return', ReturnOrder, work order or None) for mode A, ('task', WorkTask, work order or None) for mode B."""
    if body_wo_id:
        wo = db.scalar(select(WorkOrder).where(WorkOrder.id == body_wo_id, WorkOrder.tenant_id == user.tenant_id))
        if wo is None:
            bad(404, "工单不存在")
        if wo.return_order_id:
            body_return_id = wo.return_order_id
        elif wo.work_task_id:
            body_task_id = wo.work_task_id
        else:
            bad(409, "这张工单还没放行：放行后才能逐件登记")
    if bool(body_return_id) == bool(body_task_id):
        bad(422, "请指定退货单（return_id）或作业任务（task_id）其中一个")
    if body_return_id:
        row = db.scalar(select(ReturnOrder).where(ReturnOrder.id == body_return_id, ReturnOrder.tenant_id == user.tenant_id).with_for_update())
        if row is None:
            bad(404, "退货单不存在")
        wo = db.scalar(select(WorkOrder).where(WorkOrder.tenant_id == user.tenant_id, WorkOrder.return_order_id == row.id)
                       .order_by(WorkOrder.received_at.desc()).limit(1))
        return "return", row, wo
    task = db.scalar(select(WorkTask).where(WorkTask.id == body_task_id, WorkTask.tenant_id == user.tenant_id).with_for_update())
    if task is None:
        bad(404, "作业任务不存在")
    wo = db.scalar(select(WorkOrder).where(WorkOrder.tenant_id == user.tenant_id, WorkOrder.work_task_id == task.id)
                   .order_by(WorkOrder.received_at.desc()).limit(1))
    return "task", task, wo


def _check_parent_open(kind: str, parent: Any) -> None:
    if kind == "return":
        if parent.source == "unknown" and parent.status == "unclaimed":
            bad(409, "无主包裹要先由货主认领，才能逐件登记")
        if parent.status not in ("received", "inspected"):
            label = {"expected": "待到货", "completed": "已完成", "unclaimed": "无主待认领"}.get(parent.status, parent.status)
            bad(409, f"退货单 {parent.rma_no} 是「{label}」：先收货（扫运单号或 RMA）；退货单完成后不能再登记")
        return
    from ext.hrsync import task_scope
    task_type = task_scope(parent)["task_type"]
    if parent.kind != "return" and task_type not in MODE_B_TASK_TYPES:
        bad(409, "这个作业任务不是退货 / 维修类任务，不能逐件登记")
    if parent.status not in ("released", "accepted", "in_progress"):
        label = {"completed": "已完成", "cancelled": "已取消", "exception": "异常"}.get(parent.status, parent.status)
        bad(409, f"作业任务是「{label}」：只有已放行、已接、进行中的任务可以登记")


def _parent_scope(db: Session, kind: str, parent: Any, wo: Optional[WorkOrder]) -> dict:
    """client code, work package, frozen SOP revision of the parent."""
    from ext.hrjobs import sop_revision_out
    from ext.hrsync import task_scope
    if kind == "return":
        package = (wo.work_package_code or "") if wo else ""
        sop = sop_revision_out(_json(wo.sop_revision_json, None)) if wo else None
        return {"client_code": parent.client_code, "package": package, "sop": sop}
    payload = _json(parent.payload, {})
    payload = payload if isinstance(payload, dict) else {}
    sop = sop_revision_out(payload.get("sop_revision")) or (sop_revision_out(_json(wo.sop_revision_json, None)) if wo else None)
    return {"client_code": parent.client_code or (wo.owner_code if wo else ""), "package": task_scope(parent)["work_package_code"] or "",
            "sop": sop}


def _parcel_required(db: Session, user: User, kind: str, parent: Any, scope: dict) -> list[str]:
    std = G.resolve(db, user.tenant_id, scope["client_code"], scope["package"])
    return G.required(G.content(std), "receive")


@router.post("/return-units", status_code=201)
def create_units(body: UnitsIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Register units of a received return (mode A) or of a return / repair task (mode B): one per scanned serial / IMEI
    (`serials`), or `quantity` units without serials. The parcel photos of the standard (receive step: outer box with label,
    seal) must be on the return / task first (here in photo_ids, or POST /return-units/parcel-photos)."""
    G.ensure_default(db, user.tenant_id)
    kind, parent, wo = _resolve_parent(db, user, body.return_id, body.task_id, body.work_order_id)
    _check_parent_open(kind, parent)
    scope = _parent_scope(db, kind, parent, wo)
    _gate_parent(db, user, parent, kind)
    if bool(body.serials) == bool(body.quantity):
        bad(422, "扫序列号 / IMEI（serials）或填没有序列号的数量（quantity），二选一")
    entries = [_clean_serial(s) for s in body.serials] if body.serials else [("", "")] * body.quantity
    seen: set[str] = set()
    for serial, imei in entries:
        for code in (serial, imei):
            if code and code in seen:
                bad(409, f"{code} 在这次扫描里出现了两次")
            if code:
                seen.add(code)
                _check_duplicate(db, user.tenant_id, code)
    sku = None
    if kind == "return":
        if not body.sku:
            bad(422, "模式 A（我方库存）要扫 SKU / 条码")
        sku = resolve_sku(db, user.tenant_id, body.sku, parent.client_code)
        if sku.client_code != parent.client_code:
            bad(403, f"{sku.sku} 不属于货主 {parent.client_code}")
    if body.category and body.category not in G.CATEGORIES:
        bad(422, "品类不认识：" + body.category)
    if body.return_reason and body.return_reason not in G.RETURN_REASONS:
        bad(422, "退货原因不认识：" + body.return_reason)
    ref_type = "return" if kind == "return" else "task"
    parcel = _attach(db, user, ref_type, parent.id, scope["client_code"], body.photo_ids, _parcel_required(db, user, kind, parent, scope))
    std = G.resolve(db, user.tenant_id, scope["client_code"], scope["package"])
    value = body.declared_value_minor if body.declared_value_minor is not None else int(getattr(sku, "declared_value_minor", 0) or 0)
    sop = json.dumps(scope["sop"], ensure_ascii=False) if scope["sop"] else None
    units = []
    for serial, imei in entries:
        unit = ReturnUnit(tenant_id=user.tenant_id, unit_no=unit_no(), mode="A" if kind == "return" else "B",
                          return_id=parent.id if kind == "return" else None, task_id=parent.id if kind == "task" else None,
                          work_order_id=wo.id if wo else None, work_package_code=scope["package"], client_code=scope["client_code"] or "",
                          sku_id=sku.id if sku else None, sku=(sku.sku if sku else body.sku.strip())[:120], serial_no=serial, imei=imei,
                          category=body.category, return_reason=body.return_reason, declared_value_minor=value,
                          platform_disposition_code=body.platform_disposition_code.strip(), grade_standard_id=std.id,
                          grade_standard_version=std.version, sop_revision_json=sop, status="received", received_by=user.employee_no or "",
                          notes=body.notes, created_by=user.id)
        db.add(unit)
        _flush_unique(db, serial or imei)
        _event(db, user, unit, "receive", f"登记（{'模式 A 我方库存' if unit.mode == 'A' else '模式 B 仓库方库存'}，"
               f"{parent.rma_no if kind == 'return' else _parent_no(db, unit)}；等级标准第 {std.version} 版）", parcel if not units else None,
               notes=body.notes)
        units.append(unit)
    if kind == "return":
        line = db.scalar(select(ReturnLine).where(ReturnLine.return_id == parent.id, ReturnLine.sku_id == sku.id)
                         .order_by(ReturnLine.grade, ReturnLine.id).limit(1))
        if line is None:
            line = ReturnLine(return_id=parent.id, sku_id=sku.id, sku=sku.sku, expected_qty=0, received_qty=0)
            db.add(line)
        line.received_qty = (line.received_qty or 0) + len(units)
    db.commit()
    return {"count": len(units), "units": [unit_dict(db, u) for u in units]}


class ParcelPhotosIn(BaseModel):
    return_id: str = Field(default="", max_length=36)
    task_id: str = Field(default="", max_length=36)
    photo_ids: list[str] = Field(min_length=1, max_length=20)


@router.post("/return-units/parcel-photos")
def parcel_photos(body: ParcelPhotosIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Attach the parcel photos (receive step) to the return (mode A) or task (mode B) before registering units."""
    G.ensure_default(db, user.tenant_id)
    kind, parent, wo = _resolve_parent(db, user, body.return_id, body.task_id, "")
    scope = _parent_scope(db, kind, parent, wo)
    _gate_parent(db, user, parent, kind)
    photos = _attach(db, user, "return" if kind == "return" else "task", parent.id, scope["client_code"], body.photo_ids, [])
    db.commit()
    have = _kinds(db, user.tenant_id, "return" if kind == "return" else "task", parent.id)
    need = _parcel_required(db, user, kind, parent, scope)
    return {"attached": photos, "required": need, "missing": [k for k in need if k not in have]}


@router.get("/return-units/parcel-requirements")
def parcel_requirements(return_id: str = "", task_id: str = "", user: User = Depends(require_roles("admin", "worker")),
                        db: Session = Depends(db_session)):
    from ext.photos import LABELS, VIDEO_KINDS
    G.ensure_default(db, user.tenant_id)
    kind, parent, wo = _resolve_parent(db, user, return_id, task_id, "")
    scope = _parent_scope(db, kind, parent, wo)
    need = _parcel_required(db, user, kind, parent, scope)
    have = _kinds(db, user.tenant_id, "return" if kind == "return" else "task", parent.id)
    db.commit()
    return {"required": [{"kind": k, "label": LABELS.get(k, k), "video": k in VIDEO_KINDS, "done": k in have} for k in need],
            "missing": [k for k in need if k not in have], "mode": "A" if kind == "return" else "B"}


# ── per-unit steps ───────────────────────────────────────────────────────────

def _state(value: Optional[str], allowed: dict, what: str) -> Optional[str]:
    if value is None:
        return None
    if value not in allowed:
        bad(422, f"{what}只能是：" + "、".join(f"{k}（{v}）" for k, v in allowed.items()))
    return value


def _quarantine(db: Session, user: User, unit: ReturnUnit, state: str, source: str) -> None:
    """Battery damaged / swollen: stop now (专项方案 2.1 锂电池规则)."""
    if unit.status != "battery_quarantine":
        unit.status_before_quarantine = unit.status
    unit.battery_state, unit.status = state, "battery_quarantine"
    _book_hold(db, user, unit, f"锂电隔离（{G.BATTERY_STATES[state]}）· {unit.unit_no}", battery=True)
    raise_exception(db, user.tenant_id, "battery_quarantine",
                    f"{unit.unit_no}：{G.BATTERY_STATES[state]}（{source}）。立刻停止作业，按危险品规定隔离存放；"
                    "由持 ADR 1.3 培训（HR 技能 BATTERY）的人判定和包装", dedupe_key=f"battery:{unit.id}",
                    ref_type="return_unit", ref_id=unit.id, ref_no=unit.unit_no, severity="critical", client_code=unit.client_code)
    from ext.openapi import emit
    emit(db, user.tenant_id, unit.client_code, "return.unit_battery_quarantine",
         {"unit_no": unit.unit_no, "return_no": _parent_no(db, unit), "sku": unit.sku, "battery_state": state})


class StartIn(BaseModel):
    notes: str = Field(default="", max_length=500)


@router.post("/return-units/{unit_id}/start")
def start_unit(unit_id: str, body: StartIn = StartIn(), user: User = Depends(require_roles("admin", "worker")),
               db: Session = Depends(db_session)):
    """Optional: the worker starts on the unit (minutes of the inspection are counted from here when not entered)."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    if unit.status not in ("received", "inspecting"):
        bad(409, f"{unit.unit_no} 是「{STATUS_LABELS.get(unit.status, unit.status)}」，不能再开始初检")
    gate_step(db, user, unit, "inspect")
    unit.status, unit.started_at = "inspecting", utcnow()
    _event(db, user, unit, "start", "开始初检", notes=body.notes)
    db.commit()
    return unit_dict(db, unit)


class InspectUnitIn(BaseModel):
    use_state: str
    accessories_complete: bool
    lock_state: Optional[str] = None  # None keeps the unit's value (a new unit: 'unknown' = 未查); never assumed 'none'
    battery_state: str
    battery_health_pct: Optional[int] = Field(default=None, ge=0, le=100)
    data_state: str = ""
    category: Optional[str] = Field(default=None, max_length=40)
    return_reason: Optional[str] = Field(default=None, max_length=60)
    declared_value_minor: Optional[int] = Field(default=None, ge=0, le=100_000_000)
    platform_disposition_code: Optional[str] = Field(default=None, max_length=60)
    serial_no: Optional[str] = Field(default=None, max_length=120)
    imei: Optional[str] = Field(default=None, max_length=40)
    has_defect: bool = False
    warranty_repair: bool = False
    return_to_consumer_date: Optional[date] = None
    photo_ids: list[str] = Field(default_factory=list, max_length=30)
    minutes: Optional[float] = Field(default=None, ge=0, le=600)
    notes: str = Field(default="", max_length=2000)


@router.post("/return-units/{unit_id}/inspect")
def inspect_unit(unit_id: str, body: InspectUnitIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """R03 初检 (+ R04 photos). A damaged / swollen battery stops the unit (no photo requirement then: safety first)."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    reopen = _quarantine_pending(unit)  # 隔离待定 on the client's instruction (e.g. a quick-QC piece without an inspection record)
    if unit.status not in ("received", "inspecting", "inspected") and not reopen:
        bad(409, f"{unit.unit_no} 是「{STATUS_LABELS.get(unit.status, unit.status)}」：初检只能在分级之前做")
    gate_step(db, user, unit, "inspect")
    _state(body.use_state, G.USE_STATES, "使用状态")
    if body.use_state == "sealed" and unit.use_state in ("opened_unused", "used", "refurbished"):
        # UWG: once a unit is recorded as opened / used / refurbished it never goes back to 未开封 (a re-inspection of a
        # 隔离待定 unit included), so it can only become B 品, 退回货主 … and never new-goods stock again.
        bad(422, f"{unit.unit_no} 已记为「{G.USE_STATES[unit.use_state]}」，不能改成未开封：开封过的退货不能当新品卖（UWG）")
    _state(body.lock_state, G.LOCK_STATES, "锁状态")
    _state(body.battery_state, G.BATTERY_STATES, "电池状态")
    if body.data_state:
        _state(body.data_state, G.DATA_STATES, "数据状态")
    if body.category:
        _state(body.category, G.CATEGORIES, "品类")
    if body.return_reason:
        _state(body.return_reason, G.RETURN_REASONS, "退货原因")
    if body.data_state in ("wiped", "media_destroyed"):
        bad(422, "初检时不能记「已擦除 / 存储已销毁」：擦除要有证书，在测试步骤（或擦除工序）记")
    if body.data_state == "sealed_no_data" and body.use_state != "sealed":
        bad(422, "「未开封，没有个人数据」只能用于未开封的件：开封过的请选「没有存储」或「待擦除」")
    for field in ("category", "return_reason", "declared_value_minor", "platform_disposition_code"):
        value = getattr(body, field)
        if value is not None:
            setattr(unit, field, value.strip() if isinstance(value, str) else value)
    if body.serial_no is not None or body.imei is not None:
        serial, imei = _clean_serial(SerialIn(serial_no=body.serial_no or unit.serial_no, imei=body.imei or unit.imei))
        for code in {serial, imei} - {"", unit.serial_no, unit.imei}:
            _check_duplicate(db, user.tenant_id, code, unit.id)
        changed = (serial, imei) != (unit.serial_no, unit.imei)
        unit.serial_no, unit.imei = serial, imei
        if changed:
            _flush_unique(db, serial or imei)
    unit.use_state, unit.accessories_complete = body.use_state, body.accessories_complete
    if body.lock_state is not None:
        unit.lock_state = body.lock_state
    elif not unit.lock_state:
        unit.lock_state = "unknown"
    unit.battery_health_pct, unit.has_defect = body.battery_health_pct, body.has_defect
    unit.warranty_repair, unit.return_to_consumer_date = body.warranty_repair, body.return_to_consumer_date
    if body.data_state:
        unit.data_state = body.data_state
    cont = _standard(db, unit)
    if body.battery_state in G.BATTERY_STOP:
        photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, [])
        _quarantine(db, user, unit, body.battery_state, "初检时发现")
        _event(db, user, unit, "battery_stop", f"初检时发现{G.BATTERY_STATES[body.battery_state]}：流程停止，锂电隔离", photos,
               notes=body.notes)
        db.commit()
        return _done_response(db, unit, user, stopped=True,
                              message=f"{G.BATTERY_STATES[body.battery_state]}：立刻停止作业，放锂电隔离位，由持 ADR 1.3 培训的人处理")
    unit.battery_state = body.battery_state
    if not unit.category:  # fail-safe: without a category the data / lock / test rules cannot be decided (a phone stays a phone)
        bad(422, "先选品类：品类决定要不要判断数据、查锁和做功能测试。没选品类的件按有存储、要查锁的设备处理，不能就这样初检")
    if unit.data_state == "sealed_no_data" and unit.use_state != "sealed":
        bad(422, f"使用状态改成了「{G.USE_STATES[unit.use_state]}」：数据要重新判断，选「没有存储」或「待擦除」")
    if not unit.data_state and G.has_storage(cont, unit.category, unit.imei):
        bad(422, "先判断有没有存储：选「没有存储」或「待擦除」"
                 + ("（未开封、没开过机的可选「未开封，没有个人数据」）" if unit.use_state == "sealed" else "")
                 + f"。{G.CATEGORIES.get(unit.category, '') or '有 IMEI 的设备'}按等级标准是有存储的设备")
    photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, _inspect_set(cont, unit))
    first = unit.inspected_at is None
    if reopen:  # the old 隔离待定 decision is over: graded and decided again (the stock stays held until then)
        unit.disposition, unit.disposition_status, unit.disposition_reason = "", "", ""
        _reset_approval(unit)
    unit.status, unit.inspected_by, unit.inspected_at = "inspected", user.employee_no or "", utcnow()
    unit.inspect_minutes = _minutes(body.minutes, unit.started_at) if first or body.minutes is not None else unit.inspect_minutes
    if unit.return_id:
        ret = db.get(ReturnOrder, unit.return_id)
        if ret is not None and ret.status == "received":
            ret.status = "inspected"
    _done(db, user, unit, "inspect")
    extra = _evidence_steps(db, user, unit, cont)
    need, why = G.needs_function_test(cont, use_state=unit.use_state, category=unit.category, value_minor=unit.declared_value_minor,
                                      reason=unit.return_reason)
    _event(db, user, unit, "inspect", f"初检{'（隔离待定，按客户指示重新处理）' if reopen else '' if first else '（更正）'}：{G.USE_STATES[unit.use_state]}，配件{'齐全' if unit.accessories_complete else '不全'}，"
           f"{G.LOCK_STATES.get(unit.lock_state, unit.lock_state)}，{G.BATTERY_STATES[unit.battery_state]}"
           + (f"，电池健康度 {unit.battery_health_pct} %" if unit.battery_health_pct is not None else "")
           + (f"，数据：{G.DATA_STATES.get(unit.data_state, unit.data_state)}" if unit.data_state else "")
           + ("，有缺陷" if unit.has_defect else "") + (f"；功能测试：{'要测' if need else '不用测'}（{why}）")
           + ("；照片组齐全" if "photo" in extra else ""), photos, notes=body.notes)
    db.commit()
    return _done_response(db, unit, user, test_required=need, test_reason=why)


class FunctionTestIn(BaseModel):
    function_result: str
    fault_code: str = Field(default="", max_length=60)
    lock_state: Optional[str] = None
    battery_state: Optional[str] = None
    battery_health_pct: Optional[int] = Field(default=None, ge=0, le=100)
    data_state: Optional[str] = None
    data_certificate_ref: str = Field(default="", max_length=120)
    serial_match: Optional[bool] = None
    test_tool: str = Field(default="", max_length=120)
    photo_ids: list[str] = Field(default_factory=list, max_length=20)
    minutes: Optional[float] = Field(default=None, ge=0, le=600)
    notes: str = Field(default="", max_length=2000)


@router.post("/return-units/{unit_id}/test")
def function_test_unit(unit_id: str, body: FunctionTestIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """R05a 功能测试 / 分流 only: scripted diagnostic software, pass / NTF / fail, lock and serial check, battery health.
    No electronic fault diagnosis (R05b) and no component-level work: a fail gets a fault code and goes to grading."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    if unit.status not in ("inspected", "graded"):
        bad(409, f"{unit.unit_no} 是「{STATUS_LABELS.get(unit.status, unit.status)}」：功能测试在初检之后、定处置之前做")
    gate_step(db, user, unit, "test")
    if body.function_result not in ("pass", "ntf", "fail"):
        bad(422, "测试结果只能是 pass（通过）、ntf（未发现故障）或 fail（不通过）")
    if body.function_result == "fail" and not body.fault_code.strip():
        bad(422, "不通过要写故障代码（按品类的代码表）")
    _state(body.lock_state, G.LOCK_STATES, "锁状态")
    _state(body.battery_state, G.BATTERY_STATES, "电池状态")
    _state(body.data_state, G.DATA_STATES, "数据状态")
    if body.data_state in ("wiped", "media_destroyed") and not body.data_certificate_ref.strip():
        bad(422, "已擦除 / 存储已销毁要填证书号（逐台证书）")
    if body.data_state == "sealed_no_data" and unit.use_state != "sealed":
        bad(422, "「未开封，没有个人数据」只能用于未开封的件")
    if body.battery_state in G.BATTERY_STOP:
        photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, [])
        _quarantine(db, user, unit, body.battery_state, "测试时发现")
        _event(db, user, unit, "battery_stop", f"测试时发现{G.BATTERY_STATES[body.battery_state]}：流程停止，锂电隔离", photos,
               notes=body.notes)
        db.commit()
        return _done_response(db, unit, user, stopped=True,
                              message=f"{G.BATTERY_STATES[body.battery_state]}：立刻停止作业，放锂电隔离位，由持 ADR 1.3 培训的人处理")
    cont = _standard(db, unit)
    photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, G.required(cont, "test"))
    warning = ""
    if _step_mapping(db, unit, "test") is None:  # no CDW repair / test package mapped: the return's package carries the test
        package = unit.work_package_code or ""
        warning = TEST_UNMAPPED + (f"（{package}）" if package else "（这件没有工作包）")
        raise_exception(db, user.tenant_id, "return_test_unmapped",
                        warning + "。默认分工里功能测试属于维修 / 测试工作包（CDW 服务合同，Dienstvertrag）：请在 HR 给任务类型 repair "
                        "建映射（工作包、作业代码）；没建之前测试按退货的工作包记", dedupe_key=f"ret-test-unmapped:{package or '-'}",
                        ref_type="work_package", ref_id=package, ref_no=package or unit.unit_no, severity="warning")
    unit.function_result, unit.fault_code, unit.test_tool = body.function_result, body.fault_code.strip(), body.test_tool.strip()
    if body.lock_state:
        unit.lock_state = body.lock_state
    if body.battery_state:
        unit.battery_state = body.battery_state
    if body.battery_health_pct is not None:
        unit.battery_health_pct = body.battery_health_pct
    if body.data_state:
        unit.data_state, unit.data_certificate_ref = body.data_state, body.data_certificate_ref.strip()
    regrade = unit.status == "graded"
    unit.status, unit.tested_by, unit.tested_at = "inspected", user.employee_no or "", utcnow()
    unit.test_minutes = _minutes(body.minutes)
    if body.serial_match is False:
        raise_exception(db, user.tenant_id, "return_serial_mismatch", f"{unit.unit_no}：设备里读出的序列号 / IMEI 和外壳 / 包装上的不一致，请核对",
                        dedupe_key=f"serial-mismatch:{unit.id}", ref_type="return_unit", ref_id=unit.id, ref_no=unit.unit_no,
                        client_code=unit.client_code, needs_client=unit.mode == "A")
    _done(db, user, unit, "test")
    _event(db, user, unit, "test", f"功能测试（R05a）：{G.FUNCTION_RESULTS[unit.function_result]}"
           + (f"，故障代码 {unit.fault_code}" if unit.fault_code else "") + (f"，{G.LOCK_STATES[unit.lock_state]}")
           + ("，序列号不一致" if body.serial_match is False else "，序列号一致" if body.serial_match else "")
           + (f"，工具 {unit.test_tool}" if unit.test_tool else "")
           + (f"，数据：{G.DATA_STATES.get(unit.data_state, unit.data_state)}" if body.data_state else "")
           + (f"（证书 {unit.data_certificate_ref}）" if body.data_state and unit.data_certificate_ref else "")
           + ("；已分级的要重新分级" if regrade else ""), photos, notes=body.notes, staff_note=warning)
    db.commit()
    return _done_response(db, unit, user, regrade_needed=regrade, warning=warning)


class GradeUnitIn(BaseModel):
    grade: str = Field(min_length=1, max_length=12)
    photo_ids: list[str] = Field(default_factory=list, max_length=20)
    minutes: Optional[float] = Field(default=None, ge=0, le=600)
    notes: str = Field(default="", max_length=2000)


@router.post("/return-units/{unit_id}/grade")
def grade_unit(unit_id: str, body: GradeUnitIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """R06 分级 by the unit's pinned standard version; the channel follows the use state. Regrading is possible until a
    disposition waits for / has approval or is executed (e.g. refurbish → clean → regrade)."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    cont = _standard(db, unit)
    _battery_stop_guard(unit)
    regrade_ok = (unit.status == "dispositioned" and (unit.disposition_status in ("proposed", "rejected") or _blocked_decision(unit, cont))
                  or _quarantine_pending(unit))
    if unit.status not in ("inspected", "graded") and not regrade_ok:
        bad(409, f"{unit.unit_no} 是「{STATUS_LABELS.get(unit.status, unit.status)}」"
                 + (f"（{DISPOSITION_STATUS_LABELS.get(unit.disposition_status, '')}）" if unit.disposition_status else "")
                 + "：先初检；处置已在审批或已执行的不能再改等级")
    gate_step(db, user, unit, "grade")
    if not unit.category and unit.status == "inspected":  # inspected before the category was required: inspect again first
        bad(409, f"先选品类：{unit.unit_no} 还没有品类，按标准决定不了要不要做功能测试、判断数据和查锁。请重新初检并选品类，再分级")
    gdef = G.grade_def(cont, body.grade.strip().upper())
    if gdef is None:
        bad(422, f"等级 {body.grade} 不在这件适用的等级标准（第 {unit.grade_standard_version} 版）里：可选 "
                 + "、".join(g["name"] for g in cont["grades"]))
    need, why = G.needs_function_test(cont, use_state=unit.use_state, category=unit.category, value_minor=unit.declared_value_minor,
                                      reason=unit.return_reason)
    if need and unit.function_result == "untested":
        bad(409, f"按等级标准这件要先做功能测试（R05a）：{why}")
    if gdef.get("function_ok_required") and unit.function_result == "fail":
        bad(409, f"功能测试不通过，不能评「{gdef['name']}」")
    photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, G.required(cont, "grade"))
    if regrade_ok and unit.stock_state in ("hold", "damaged"):
        _unbook(db, user, unit, "重新分级")
    channel = G.channel_for(cont, unit.use_state)
    sellable = bool(gdef.get("sellable")) and gdef["code"] not in G.NEVER_SELLABLE_GRADES
    old = unit.grade
    unit.grade, unit.grade_label, unit.grade_sellable = gdef["code"], gdef["name"], sellable
    unit.channel, unit.channel_label = channel.get("channel", ""), channel.get("label", "")
    if regrade_ok:
        unit.disposition, unit.disposition_status, unit.disposition_reason = "", "", ""
        _reset_approval(unit)
    unit.status, unit.graded_by, unit.graded_at = "graded", user.employee_no or "", utcnow()
    unit.grade_minutes = _minutes(body.minutes)
    _done(db, user, unit, "grade")
    from ext.openapi import emit
    emit(db, user.tenant_id, unit.client_code, "return.unit_graded",
         {"unit_no": unit.unit_no, "return_no": _parent_no(db, unit), "sku": unit.sku, "grade": unit.grade, "grade_label": unit.grade_label,
          "standard_version": unit.grade_standard_version, "use_state": unit.use_state, "channel": unit.channel,
          "function_result": unit.function_result})
    default = G.default_disposition(cont, gdef, unit.use_state)
    _event(db, user, unit, "grade", f"分级：{gdef['name']}" + (f"（原 {old}）" if old and old != gdef["code"] else "")
           + f"；渠道：{unit.channel_label or '—'}；默认处置：{G.DISPOSITIONS.get(default, '—')}", photos, notes=body.notes)
    db.commit()
    return _done_response(db, unit, user, default_disposition=default, allowed_dispositions=gdef["allowed_dispositions"])


class DispositionIn(BaseModel):
    disposition: str
    reason: str = Field(default="", max_length=500)
    sop_checks_confirmed: bool = False  # required (true) when the unit's SOP revision has checks
    notes: str = Field(default="", max_length=2000)


def _check_disposition(unit: ReturnUnit, cont: dict, disposition: str, *, battery: bool = False) -> None:
    status, problem = _disposition_problem(unit, cont, disposition, battery=battery)
    if status:
        bad(status, problem)


def _sop_revision(db: Session, unit: ReturnUnit) -> tuple[Optional[dict], Optional[dict], bool]:
    """(frozen revision of the unit, the revision HR's stored snapshot holds for it — the same one, else the current
    published revision of that SOP — , same). The PDA shows the steps and checks of that revision."""
    from ext import hrsync
    frozen = _json(unit.sop_revision_json, None)
    if not frozen:
        return None, None, False
    snap = hrsync.snapshot_payload(hrsync.current_snapshot(db, unit.tenant_id))
    revisions = [r for r in snap.get("sop_revisions") or [] if isinstance(r, dict)]
    same = next((r for r in revisions if str(r.get("id")) == str(frozen.get("id"))), None)
    current = same or next((r for r in revisions if r.get("sop_code") == frozen.get("code")), None)
    return frozen, current, bool(same)


def sop_checks(db: Session, unit: ReturnUnit) -> list[str]:
    """The check items of the unit's SOP revision (the tick boxes on the PDA); [] when none or no revision."""
    _, rev, _ = _sop_revision(db, unit)
    steps = (rev or {}).get("steps") or []
    return [str(c) for s in steps if isinstance(s, dict) for c in (s.get("checks") or []) if str(c).strip()]


@router.post("/return-units/{unit_id}/disposition")
def disposition_unit(unit_id: str, body: DispositionIn, user: User = Depends(require_roles("admin", "worker")),
                     db: Session = Depends(db_session)):
    """Decide what happens to the unit. destroy / parts_harvest (and what the standard lists) wait for the client's
    approver; repair queues the unit for a module-swap repair (awaiting_repair). Mode A: everything except restock /
    repack_relabel is booked on hold in quarantine now."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    cont = _standard(db, unit)
    _battery_stop_guard(unit)
    changeable = (unit.status == "dispositioned" and (unit.disposition_status in ("proposed", "rejected") or _blocked_decision(unit, cont))
                  or _quarantine_pending(unit))  # 隔离待定: decided again on the client's instruction
    if unit.status != "graded" and not changeable:
        bad(409, f"{unit.unit_no} 是「{STATUS_LABELS.get(unit.status, unit.status)}」：先分级再定处置；在审批或已批准的处置不能改")
    gate_step(db, user, unit, "grade")
    d = body.disposition
    _check_disposition(unit, cont, d)
    if d == "destroy" and len(body.reason.strip()) < 5:
        bad(422, "销毁必须写原因（至少 5 个字），再由客户审批")
    checks = sop_checks(db, unit)
    if checks and not body.sop_checks_confirmed:
        bad(409, f"SOP 检查项还没确认：这件的 SOP 有 {len(checks)} 项检查（{'；'.join(checks[:5])}），逐项检查后勾选确认再定处置")
    data_note = _data_note(unit, cont, d)
    approval = G.needs_approval(cont, d)
    unit.disposition, unit.disposition_reason = d, body.reason.strip()
    _reset_approval(unit)
    unit.dispositioned_by, unit.dispositioned_at, unit.dispositioned_by_id = user.employee_no or "", utcnow(), user.id
    if d == "repair":
        unit.status, unit.disposition_status = "awaiting_repair", "proposed"
    else:
        unit.status, unit.disposition_status = "dispositioned", "awaiting_approval" if approval else "proposed"
    if d in ("restock", "repack_relabel"):
        if unit.stock_state in ("hold", "damaged"):
            _unbook(db, user, unit, "改为上架类处置")
    else:
        _book_hold(db, user, unit, _hold_reason(unit) if d != "repair" else f"待维修（只换模块）· {unit.unit_no}")
    from ext.openapi import emit
    if approval:
        _ask_approval(db, user, unit, f"{unit.unit_no}（{unit.sku}，等级 {unit.grade or '—'}）建议「{G.DISPOSITIONS[d]}」，等客户审批："
                      + reason_summary(unit))
        emit(db, user.tenant_id, unit.client_code, "return.destroy_approval_needed", approval_payload(db, unit))
    emit(db, user.tenant_id, unit.client_code, "return.unit_dispositioned",
         {"unit_no": unit.unit_no, "return_no": _parent_no(db, unit), "sku": unit.sku, "grade": unit.grade, "disposition": d,
          "disposition_status": unit.disposition_status})
    sop = _json(unit.sop_revision_json, None) or {}
    _event(db, user, unit, "disposition", f"处置：{G.DISPOSITIONS[d]}（{DISPOSITION_STATUS_LABELS[unit.disposition_status]}）"
           + (f"；原因：{reason_summary(unit)}" if approval else "")
           + (f"；{_hold_reason(unit)}，库存冻结，正常出库不拣" if d == "b_stock" else "")
           + ("；只换模块，不做元件级维修和电子故障诊断，进维修队列" if d == "repair" else "")
           + (f"；SOP 检查项已逐项确认（{sop.get('code', '')} 第 {sop.get('no', '')} 版，{len(checks)} 项）" if checks else "")
           + (f"；{data_note}" if data_note else ""), notes=_join_notes(unit.disposition_reason and f"原因：{unit.disposition_reason}", body.notes))
    db.commit()
    return _done_response(db, unit, user, approval_required=approval, warning=data_note)


class ApproveIn(BaseModel):
    approver_name: str = Field(min_length=2, max_length=160)
    reason: str = Field(min_length=5, max_length=500)
    waste_decision: str
    approval_ref: str = Field(default="", max_length=160)  # the client's written approval (mail / letter id): required for admins
    espr_exemption: str = Field(default="", max_length=40)  # grading.ESPR_EXEMPTIONS: required to destroy apparel / footwear judged a product

    @field_validator("waste_decision")
    @classmethod
    def _waste(cls, v):
        if v not in ("product", "waste"):
            raise ValueError("要先判定是产品（product）还是废物（waste）")
        return v


class RejectIn(BaseModel):
    reason: str = Field(min_length=2, max_length=500)
    approver_name: str = Field(default="", max_length=160)


def _norm_name(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def _internal_name(db: Session, tenant_id: str, name: str) -> bool:
    """The name is one of our own WMS accounts (user name or display name of an admin / worker account)."""
    key = _norm_name(name)
    if not key:
        return False
    rows = db.execute(select(User.username, User.display_name).where(User.tenant_id == tenant_id, User.role != "client")).all()
    return any(key in (_norm_name(u), _norm_name(n)) for u, n in rows)


def _disposition_setter(db: Session, unit: ReturnUnit) -> str:
    """The account that set the current disposition (rows from before dispositioned_by_id: the latest decision event)."""
    if unit.dispositioned_by_id:
        return unit.dispositioned_by_id
    ev = db.scalar(select(ReturnUnitEvent).where(ReturnUnitEvent.unit_id == unit.id, ReturnUnitEvent.step.in_(("disposition", "battery")))
                   .order_by(ReturnUnitEvent.created_at.desc(), ReturnUnitEvent.id.desc()).limit(1))
    return ev.actor_id if ev is not None else ""


def _close_approval(db: Session, user: User, unit: ReturnUnit, resolution: str) -> None:
    row = db.scalar(select(WmsException).where(WmsException.tenant_id == user.tenant_id, WmsException.dedupe_key == f"ret-approval:{unit.id}"))
    if row is not None and row.status == "open":
        row.status, row.resolution, row.resolved_by, row.resolved_at = "resolved", resolution[:2000], user.id, utcnow()


@router.post("/return-units/{unit_id}/approve")
def approve_unit(unit_id: str, body: ApproveIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """The client's approval of destroy / parts_harvest / … (a client account of that client, or an admin recording the
    client's written approval with its reference). Never automatic. approver_name = the client's person, never one of our
    accounts; the account that set the disposition cannot approve it (four eyes; a client account approves its own)."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    if unit.disposition_status != "awaiting_approval":
        bad(409, f"{unit.unit_no} 没有在等审批（{DISPOSITION_STATUS_LABELS.get(unit.disposition_status, '未定处置')}）")
    ref, name, exemption = body.approval_ref.strip(), body.approver_name.strip(), body.espr_exemption.strip()
    if user.role != "client" and len(ref) < 3:
        bad(422, "管理员代录客户的批准要填书面批准编号（approval_ref：客户邮件 / 信函的编号，至少 3 个字）：没有客户的书面批准不能代录")
    if _internal_name(db, user.tenant_id, name):
        bad(422, f"审批人「{name}」是我方 WMS 账号的名字：审批人要写客户方批准的人（姓名，最好加公司）")
    if user.role != "client" and user.id == _disposition_setter(db, unit):
        bad(409, "四眼原则：定这个处置的账号不能自己批准。请另一位管理员按客户的书面批准代录，或由客户账号批准")
    if body.waste_decision == "waste" and unit.disposition in ("donation", "liquidation", "rtv"):
        bad(409, f"判定为废物的不能{G.DISPOSITIONS[unit.disposition]}：请先改处置为回收或销毁")
    if exemption and exemption not in G.ESPR_EXEMPTIONS:
        bad(422, "ESPR 例外依据不认识：只能是 " + "、".join(f"{k}（{v}）" for k, v in G.ESPR_EXEMPTIONS.items()))
    espr = _espr_problem(unit, body.waste_decision, exemption)
    if espr:
        bad(409, espr)
    unit.disposition_status, unit.approver_name, unit.approval_reason = "approved", name, body.reason.strip()
    unit.waste_decision, unit.approved_by, unit.approved_at = body.waste_decision, user.id, utcnow()
    unit.approval_ref = ref
    unit.espr_exemption = exemption if unit.disposition == "destroy" else ""
    _close_approval(db, user, unit, f"客户 {unit.approver_name} 已批准：{unit.approval_reason}" + (f"（书面批准 {ref}）" if ref else ""))
    warn = ""
    if unit.disposition == "destroy" and body.waste_decision == "product":
        warn = ("判定为产品仍销毁：请确认符合 KrWG § 23（产品责任）；服装、鞋类：大型企业受 ESPR 销毁禁令约束（例外要写明依据），请先核对"
                + (f"。已记例外依据：{G.ESPR_EXEMPTIONS[unit.espr_exemption]}" if unit.espr_exemption else ""))
    from ext.openapi import emit
    emit(db, user.tenant_id, unit.client_code, "return.unit_dispositioned",
         {"unit_no": unit.unit_no, "return_no": _parent_no(db, unit), "sku": unit.sku, "grade": unit.grade, "disposition": unit.disposition,
          "disposition_status": "approved", "waste_decision": unit.waste_decision})
    _event(db, user, unit, "approve", f"客户审批人 {unit.approver_name} 批准「{G.DISPOSITIONS[unit.disposition]}」；"
           f"判定：{'产品' if unit.waste_decision == 'product' else '废物'}"
           + (f"；书面批准 {ref}（管理员代录）" if user.role != "client" else "；客户账号批准")
           + (f"；ESPR 例外依据：{G.ESPR_EXEMPTIONS[unit.espr_exemption]}" if unit.espr_exemption else "") + (f"。{warn}" if warn else ""),
           notes=f"原因：{unit.approval_reason}")
    db.commit()
    return _done_response(db, unit, user, warning=warn)


@router.post("/return-units/{unit_id}/reject")
def reject_unit(unit_id: str, body: RejectIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """The client says no: the unit goes back to 'graded' for another disposition (stock stays where it is)."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    if unit.disposition_status != "awaiting_approval":
        bad(409, f"{unit.unit_no} 没有在等审批")
    unit.disposition_status, unit.status = "rejected", "graded"
    unit.approval_reason, unit.approver_name, unit.approved_by, unit.approved_at = body.reason.strip(), body.approver_name.strip(), user.id, utcnow()
    _close_approval(db, user, unit, f"客户拒绝：{body.reason.strip()}")
    _event(db, user, unit, "reject", f"客户{('（' + unit.approver_name + '）') if unit.approver_name else ''}拒绝「{G.DISPOSITIONS.get(unit.disposition, '')}」"
           "；请重新定处置", notes=f"原因：{body.reason.strip()}")
    db.commit()
    return _done_response(db, unit, user)


class ProcessIn(BaseModel):
    action: str
    photo_ids: list[str] = Field(default_factory=list, max_length=20)
    minutes: Optional[float] = Field(default=None, ge=0, le=600)
    notes: str = Field(default="", max_length=2000)


@router.post("/return-units/{unit_id}/process")
def process_unit(unit_id: str, body: ProcessIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """R07 换标 / 重新包装 and R08 清洁, once each per unit, after the disposition is decided (and approved if needed)."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    if body.action not in G.PROCESS_ACTIONS:
        bad(422, "工序只能是 relabel（换标）、repack（重新包装）或 clean（清洁 / 外观翻新）")
    if unit.status != "dispositioned" or unit.disposition_status not in ("proposed", "approved"):
        bad(409, f"{unit.unit_no} 是「{STATUS_LABELS.get(unit.status, unit.status)}」：先定处置（要审批的先批准），再做工序")
    if unit.disposition not in PROCESSABLE:
        bad(409, f"处置「{G.DISPOSITIONS.get(unit.disposition, '')}」不做{G.PROCESS_ACTIONS[body.action]}")
    processes = _json(unit.processes_json, {})
    if body.action in processes:
        bad(409, f"{unit.unit_no} 已经做过{G.PROCESS_ACTIONS[body.action]}")
    gate_step(db, user, unit, body.action)
    battery_note = battery_step_gate(db, user, unit)  # a unit packed as dangerous goods: BATTERY holders only (ADR 1.3)
    cont = _standard(db, unit)
    photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, G.required(cont, "process", body.action))
    processes[body.action] = {"by": user.employee_no or "", "at": utcnow().isoformat(), "minutes": _minutes(body.minutes)}
    unit.processes_json = json.dumps(processes, ensure_ascii=False)
    _done(db, user, unit, body.action)
    _event(db, user, unit, body.action, f"{G.PROCESS_ACTIONS[body.action]}完成", photos, notes=body.notes, staff_note=battery_note)
    db.commit()
    return _done_response(db, unit, user)


class EvidenceIn(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=20)
    notes: str = Field(default="", max_length=1000)


@router.post("/return-units/{unit_id}/evidence")
def add_evidence(unit_id: str, body: EvidenceIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """More photos / the unboxing video at any time before release; completes the photo set / video when it does."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    if unit.status in ("released", "cancelled"):
        bad(409, f"{unit.unit_no} 已{STATUS_LABELS[unit.status]}，不能再加证据")
    gate_step(db, user, unit, "evidence")
    battery_note = battery_step_gate(db, user, unit)  # quarantined / packed lithium unit: BATTERY holders only (ADR 1.3)
    photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, [])
    extra = _evidence_steps(db, user, unit, _standard(db, unit))
    _event(db, user, unit, "evidence", "补充证据" + ("；照片组齐全" if "photo" in extra else "") + ("；开箱视频" if "video" in extra else ""),
           photos, notes=body.notes, staff_note=battery_note)
    db.commit()
    return _done_response(db, unit, user)


class BatteryAlertIn(BaseModel):
    battery_state: str
    photo_ids: list[str] = Field(default_factory=list, max_length=10)
    notes: str = Field(default="", max_length=1000)


@router.post("/return-units/{unit_id}/battery-alert")
def battery_alert(unit_id: str, body: BatteryAlertIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Anyone who sees a damaged / swollen battery stops the unit at once. Not gated: reporting a hazard is not work."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    if body.battery_state not in G.BATTERY_STOP:
        bad(422, "只有电池损坏（damaged）或鼓包（swollen）才报锂电隔离")
    if unit.status in ("released", "cancelled"):
        bad(409, f"{unit.unit_no} 已{STATUS_LABELS[unit.status]}：已放行的货请在库存里处理，并报异常")
    photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, [])
    _quarantine(db, user, unit, body.battery_state, "作业中报告")
    _event(db, user, unit, "battery_stop", f"报告{G.BATTERY_STATES[body.battery_state]}：流程停止，锂电隔离", photos, notes=body.notes)
    db.commit()
    return _done_response(db, unit, user, stopped=True)


class BatteryIn(BaseModel):
    result: str
    battery_state: Optional[str] = None
    disposition: str = ""
    # a unit stopped before its category / data judgement (cannot be inspected in quarantine): the BATTERY holder records them
    category: Optional[str] = Field(default=None, max_length=40)
    data_state: Optional[str] = Field(default=None, max_length=30)
    data_certificate_ref: str = Field(default="", max_length=120)
    reason: str = Field(default="", max_length=500)
    photo_ids: list[str] = Field(default_factory=list, max_length=20)
    minutes: Optional[float] = Field(default=None, ge=0, le=600)
    notes: str = Field(default="", max_length=2000)


def _battery_data(unit: ReturnUnit, body: BatteryIn) -> str:
    """The BATTERY holder records the category and the data judgement of a quarantined unit (stopped before the inspection,
    or before the data judgement): it is not inspected, tested or switched on in quarantine. The same rules as the inspection
    / test step: a known category (only when none is recorded, a recorded one is not changed here), a known data state,
    wiped / media_destroyed with the certificate number, sealed_no_data only for a sealed unit. Returns the trail text."""
    parts = []
    category = (body.category or "").strip()
    if category:
        _state(category, G.CATEGORIES, "品类")
        if unit.category and unit.category != category:
            bad(409, f"{unit.unit_no} 已记品类「{G.CATEGORIES.get(unit.category, unit.category)}」：锂电判定只补没记的品类，不改已记的")
        if not unit.category:
            unit.category = category
            parts.append(f"品类：{G.CATEGORIES[category]}")
    data = (body.data_state or "").strip()
    if data:
        _state(data, G.DATA_STATES, "数据状态")
        cert = body.data_certificate_ref.strip()
        if data in ("wiped", "media_destroyed") and not cert:
            bad(422, "已擦除 / 存储已销毁要填证书号（逐台证书）；锂电隔离件不开机、不擦除")
        if data == "sealed_no_data" and unit.use_state != "sealed":
            bad(422, "「未开封，没有个人数据」只能用于未开封的件：开封过、没初检过的请选「没有存储」或「待擦除」")
        unit.data_state, unit.data_certificate_ref = data, cert
        parts.append(f"数据：{G.DATA_STATES[data]}" + (f"（证书 {cert}）" if cert else ""))
    return "，".join(parts)


@router.post("/return-units/{unit_id}/battery")
def handle_battery(unit_id: str, body: BatteryIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """The BATTERY-qualified person (HR skill, ADR 1.3) judges the quarantined unit: 'cleared' (no damage after all → the
    unit goes back where it stopped) or 'packed' (packed as dangerous goods, disposition recycle / return_to_client / rtv /
    destroy / quarantine; approval rules apply). Category and data state missing on the unit are recorded here
    (_battery_data); recycle / rtv need cleared device contents like any third-party handover."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    if unit.status != "battery_quarantine":
        bad(409, f"{unit.unit_no} 不在锂电隔离")
    if body.result not in ("cleared", "packed"):
        bad(422, "结果只能是 cleared（判定电池没问题）或 packed（已按危险品包装）")
    note = battery_gate(db, user, unit)
    cont = _standard(db, unit)
    recorded = _battery_data(unit, body)  # before the disposition check: the data rules see what the BATTERY holder recorded
    warning = ""
    if body.result == "cleared":
        if body.battery_state not in ("ok", "none"):
            bad(422, "判定没问题时，电池状态要写 ok（正常）或 none（没有电池）")
    else:
        _check_disposition(unit, cont, body.disposition, battery=True)
        if body.disposition == "destroy" and len(body.reason.strip()) < 5:
            bad(422, "销毁必须写原因（至少 5 个字），再由客户审批")
    photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, G.required(cont, "battery"))
    unit.battery_by, unit.battery_at, unit.battery_minutes = user.employee_no or "", utcnow(), _minutes(body.minutes)
    stop = db.scalar(select(WmsException).where(WmsException.tenant_id == user.tenant_id, WmsException.dedupe_key == f"battery:{unit.id}"))
    if body.result == "cleared":
        unit.battery_state = body.battery_state
        unit.status = unit.status_before_quarantine or "received"
        if unit.status in ("received", "inspecting"):
            unit.status = "received"
        _unbook(db, user, unit, "锂电判定没问题，离开隔离位")
        if unit.status in ("dispositioned", "awaiting_repair") and unit.disposition not in ("restock", "repack_relabel"):
            _book_hold(db, user, unit, _hold_reason(unit))
        text = (f"锂电判定：电池没问题（{G.BATTERY_STATES[unit.battery_state]}），回到「{STATUS_LABELS.get(unit.status, unit.status)}」"
                + (f"；{recorded}" if recorded else ""))
    else:
        approval = G.needs_approval(cont, body.disposition)
        data_note = _data_note(unit, cont, body.disposition)
        unit.disposition, unit.disposition_reason = body.disposition, body.reason.strip()
        _reset_approval(unit)  # an approval of the disposition before the battery stop does not carry over
        unit.disposition_status = "awaiting_approval" if approval else "proposed"
        unit.status, unit.dispositioned_by, unit.dispositioned_at = "dispositioned", user.employee_no or "", utcnow()
        unit.dispositioned_by_id = user.id
        unit.battery_handled = True  # packed as dangerous goods: process / evidence / handover by BATTERY holders only
        if approval:
            _ask_approval(db, user, unit, f"{unit.unit_no}（锂电隔离件）建议「{G.DISPOSITIONS[body.disposition]}」，等客户审批："
                          + reason_summary(unit))
            from ext.openapi import emit
            emit(db, user.tenant_id, unit.client_code, "return.destroy_approval_needed", approval_payload(db, unit))
        text = (f"锂电判定：已按危险品包装，处置「{G.DISPOSITIONS[body.disposition]}」（{DISPOSITION_STATUS_LABELS[unit.disposition_status]}）"
                + (f"；{recorded}" if recorded else "") + (f"；{data_note}" if data_note else ""))
        warning = data_note  # return_to_client with device contents on it: shown on the PDA like the disposition step
    if stop is not None and stop.status == "open":
        stop.status, stop.resolution, stop.resolved_by, stop.resolved_at = "resolved", text[:2000], user.id, utcnow()
    # the check is work either way (ret_battery to HR); battery_handling (isolation + dangerous-goods packing) only when
    # packed: a false alarm costs the client nothing
    work_event(db, user, "battery", f"{unit.id}:battery", doc_ref=unit.unit_no, client_code=unit.client_code)
    if body.result == "packed":
        _fee(db, user, unit, "battery")
    _event(db, user, unit, "battery", text, photos, staff_note=note,
           notes=_join_notes(body.result == "packed" and unit.disposition_reason and f"原因：{unit.disposition_reason}", body.notes))
    db.commit()
    return _done_response(db, unit, user, warning=warning)


class ReleaseUnitIn(BaseModel):
    handover_ref: str = Field(default="", max_length=160)
    location_code: str = Field(default="", max_length=80)
    photo_ids: list[str] = Field(default_factory=list, max_length=20)
    minutes: Optional[float] = Field(default=None, ge=0, le=600)
    notes: str = Field(default="", max_length=2000)


@router.post("/return-units/{unit_id}/release")
def release_unit(unit_id: str, body: ReleaseUnitIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Final release: the disposition is executed. restock / repack_relabel → available stock + putaway task (mode A);
    leaving dispositions need a handover reference (delivery note, EBA certificate …) and leave stock; b_stock / quarantine
    stay on hold for the client's next instruction. destroy also books the DESTROY work event and destroy_unit."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)  # compare-and-set before any stock is booked: a second simultaneous release gets 409
    if unit.status == "awaiting_repair":
        bad(409, f"{unit.unit_no} 在维修队列（只换模块）：修好后由维修单放行")
    if unit.status != "dispositioned" or unit.disposition_status not in ("proposed", "approved"):
        bad(409, f"{unit.unit_no} 是「{STATUS_LABELS.get(unit.status, unit.status)}」"
                 + (f"（{DISPOSITION_STATUS_LABELS.get(unit.disposition_status, '')}）" if unit.disposition_status else "")
                 + "：要先定处置，要审批的先由客户批准")
    d = unit.disposition
    if d == "refurbish":
        bad(409, "翻新件不直接放行：清洁 / 外观处理后重新分级，再定处置")
    gate_step(db, user, unit, "destroy" if d == "destroy" else "release")
    battery_note = battery_step_gate(db, user, unit)  # handing over a lithium unit packed as dangerous goods: BATTERY only
    cont = _standard(db, unit)
    # the same rules as when the disposition was set (UWG new goods, lock, device contents), checked again at release:
    # a disposition decided before a rule applied, or before a later finding, never leaves on the old decision
    status, problem = _disposition_problem(unit, cont, d, battery=unit.battery_state in G.BATTERY_STOP)
    if status:
        bad(409, f"{problem}（放行前复核；请重新定处置）")
    espr = _espr_problem(unit, unit.waste_decision, unit.espr_exemption)
    if espr:
        bad(409, espr)
    data_note = _data_note(unit, cont, d)
    processes = _json(unit.processes_json, {})
    if d == "repack_relabel" and not ({"relabel", "repack"} & set(processes)):
        bad(409, "换标重包：先做换标或重新包装（工序），再放行")
    if d in G.LEAVING_DISPOSITIONS and len(body.handover_ref.strip()) < 3:
        bad(422, f"「{G.DISPOSITIONS[d]}」放行要填交接单号（送货单、运单号、处理厂证书号等）")
    photos = _attach(db, user, "return_unit", unit.id, unit.client_code, body.photo_ids, G.required(cont, "release", d))
    if unit.mode == "A":
        if d in ("restock", "repack_relabel"):
            _book_available(db, user, unit, body.location_code)
        elif d in G.LEAVING_DISPOSITIONS:
            _unbook(db, user, unit, f"{G.DISPOSITIONS[d]} 交接 {body.handover_ref.strip()}")
            unit.stock_state = "out"
        elif unit.stock_state not in ("hold", "damaged"):
            _book_hold(db, user, unit, _hold_reason(unit))
    unit.handover_ref = body.handover_ref.strip()
    unit.status, unit.disposition_status = "released", "done"
    unit.released_by, unit.released_at, unit.release_minutes = user.employee_no or "", utcnow(), _minutes(body.minutes)
    if d == "destroy":
        _done(db, user, unit, "destroy")
    from ext.openapi import emit
    emit(db, user.tenant_id, unit.client_code, "return.unit_dispositioned",
         {"unit_no": unit.unit_no, "return_no": _parent_no(db, unit), "sku": unit.sku, "grade": unit.grade, "disposition": d,
          "disposition_status": "done"})
    _event(db, user, unit, "release", f"放行：{G.DISPOSITIONS[d]}已执行" + (f"；交接单号 {unit.handover_ref}" if unit.handover_ref else "")
           + ("；可售库存 + 上架任务" if unit.stock_state == "available" else
              f"；{_hold_reason(unit)}，库存冻结，正常出库不拣" if d == "b_stock" and unit.stock_state == "hold" else
              "；留在隔离位等客户指示" if unit.stock_state in ("hold", "damaged") else "")
           + (f"；{data_note}" if data_note else ""), photos, notes=body.notes, staff_note=battery_note)
    db.commit()
    return _done_response(db, unit, user, warning=data_note)


class CancelUnitIn(BaseModel):
    reason: str = Field(min_length=2, max_length=500)
    work_done: bool = False  # the admin states the steps were really done for the client: the per-step fees stay


@router.post("/return-units/{unit_id}/cancel")
def cancel_unit(unit_id: str, body: CancelUnitIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """Registered by mistake (scanned twice …): admin only. Work already reported to HR stays (it was done). The unit's
    posted per-step fees get a credit (the client does not pay for a unit that was not one), unless work_done."""
    unit = _unit(db, user, unit_id, lock=True)
    _claim(db, unit)
    if unit.status in ("released", "cancelled"):
        bad(409, f"{unit.unit_no} 已{STATUS_LABELS[unit.status]}，不能取消")
    _unbook(db, user, unit, f"单件取消：{body.reason}")
    if unit.mode == "A" and unit.return_id and unit.sku_id:
        line = db.scalar(select(ReturnLine).where(ReturnLine.return_id == unit.return_id, ReturnLine.sku_id == unit.sku_id,
                                                  ReturnLine.received_qty > 0).order_by(ReturnLine.grade, ReturnLine.id).limit(1))
        if line is not None:
            line.received_qty -= 1
    unit.status = "cancelled"
    credited = [] if body.work_done else _reverse_fees(db, user, unit)
    fee_text = ("已收的逐件费用照收（管理员确认这些工作已做）" if body.work_done else
                f"已收的逐件费用已冲销 {len(credited)} 笔（退回预付余额）" if credited else "")
    _event(db, user, unit, "cancel", "单件取消（登记错误）" + (f"；{fee_text}" if fee_text else ""), notes=f"原因：{body.reason.strip()}")
    db.commit()
    return {**unit_dict(db, unit), "fees_credited": credited, "fee_note": fee_text}


# ── reading ──────────────────────────────────────────────────────────────────

def _scoped(user: User, stmt):
    stmt = stmt.where(ReturnUnit.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(ReturnUnit.client_code == user.client_code)
    return stmt


def _filtered(user: User, *, q: str = "", serial: str = "", status: str = "", client_code: str = "", return_id: str = "",
              task_id: str = "", work_order_id: str = "", disposition_status: str = "", date_from: Optional[date] = None,
              date_to: Optional[date] = None):
    stmt = _scoped(user, select(ReturnUnit))
    code = (serial or q or "").strip()
    if code:
        up = code.upper()
        stmt = stmt.where((ReturnUnit.serial_no == up) | (ReturnUnit.imei == code) | (ReturnUnit.unit_no == up) | (ReturnUnit.sku == code))
    if status:
        stmt = stmt.where(ReturnUnit.status.in_([s for s in status.split(",") if s]))
    if client_code and user.role != "client":
        stmt = stmt.where(ReturnUnit.client_code == client_code)
    if return_id:
        stmt = stmt.where(ReturnUnit.return_id == return_id)
    if task_id:
        stmt = stmt.where(ReturnUnit.task_id == task_id)
    if work_order_id:
        stmt = stmt.where(ReturnUnit.work_order_id == work_order_id)
    if disposition_status:
        stmt = stmt.where(ReturnUnit.disposition_status == disposition_status)
    if date_from:
        stmt = stmt.where(ReturnUnit.created_at >= datetime.combine(date_from, datetime.min.time(), tzinfo=timezone.utc))
    if date_to:
        stmt = stmt.where(ReturnUnit.created_at <= datetime.combine(date_to, datetime.max.time(), tzinfo=timezone.utc))
    return stmt


@router.get("/return-units")
def list_units(q: str = "", serial: str = "", status: str = "", client_code: str = "", return_id: str = "", task_id: str = "",
               work_order_id: str = "", disposition_status: str = "", date_from: Optional[date] = None, date_to: Optional[date] = None,
               limit: int = 500, user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = _filtered(user, q=q, serial=serial, status=status, client_code=client_code, return_id=return_id, task_id=task_id,
                     work_order_id=work_order_id, disposition_status=disposition_status, date_from=date_from, date_to=date_to)
    rows = db.scalars(stmt.order_by(ReturnUnit.created_at.desc(), ReturnUnit.unit_no).limit(max(1, min(limit, 2000)))).all()
    return [unit_dict(db, u, for_client=user.role == "client") for u in rows]


def _summary(db: Session, units: list[ReturnUnit]) -> dict:
    def count(attr: str) -> dict:
        out: dict = {}
        for u in units:
            key = getattr(u, attr) or "—"
            out[key] = out.get(key, 0) + 1
        return out
    open_units = [u for u in units if u.status not in CLOSED]
    return {"total": len(units), "open": len(open_units), "closed": len(units) - len(open_units), "by_status": count("status"),
            "by_grade": count("grade"), "by_disposition": count("disposition"), "by_use_state": count("use_state"),
            "awaiting_approval": sum(1 for u in units if u.disposition_status == "awaiting_approval"),
            "battery_quarantine": sum(1 for u in units if u.status == "battery_quarantine"),
            "awaiting_repair": sum(1 for u in units if u.status == "awaiting_repair"),
            "open_units": [{"id": u.id, "unit_no": u.unit_no, "status": u.status, "status_label": STATUS_LABELS.get(u.status, u.status),
                            "disposition_status": u.disposition_status} for u in open_units[:100]],
            "can_complete": not open_units and bool(units)}


@router.get("/return-units/summary")
def units_summary(return_id: str = "", task_id: str = "", work_order_id: str = "", user: User = Depends(current_user),
                  db: Session = Depends(db_session)):
    if not (return_id or task_id or work_order_id):
        bad(422, "请指定退货单、作业任务或工单")
    rows = list(db.scalars(_filtered(user, return_id=return_id, task_id=task_id, work_order_id=work_order_id)
                           .where(ReturnUnit.status != "cancelled").order_by(ReturnUnit.created_at)).all())
    return _summary(db, rows)


EXPORT_COLUMNS = [("unit_no", "单件号"), ("parent_no", "退货单号 / 工单号"), ("client_code", "货主"), ("sku", "SKU"),
                  ("serial_no", "序列号"), ("imei", "IMEI"), ("platform_disposition_code", "平台预处置码"), ("use_state", "使用状态"),
                  ("accessories_complete", "配件齐全"), ("lock_state", "锁状态"), ("function_result", "功能测试"), ("fault_code", "故障代码"),
                  ("battery_state", "电池状态"), ("battery_health_pct", "电池健康度 %"), ("data_state", "数据状态"),
                  ("data_certificate_ref", "擦除证书号"), ("grade", "等级"), ("grade_label", "等级名称"),
                  ("grade_standard_version", "等级标准版本"), ("channel_label", "渠道"), ("disposition", "处置"),
                  ("disposition_status", "处置状态"), ("approver_name", "客户审批人"), ("waste_decision", "产品或废物"),
                  ("approved_at", "审批时间"), ("approval_ref", "书面批准编号"), ("espr_exemption", "ESPR 例外依据"),
                  ("handover_ref", "交接单号"), ("warranty_repair", "保修期内维修"),
                  ("return_to_consumer_date", "还给消费者日期"), ("status", "状态"), ("created_at", "登记时间"),
                  ("inspected_at", "初检时间"), ("graded_at", "分级时间"), ("released_at", "放行时间"), ("sop", "SOP 修订"),
                  ("photo_count", "照片 / 视频数")]


@router.get("/return-units/export.csv")
def export_units(return_id: str = "", task_id: str = "", work_order_id: str = "", client_code: str = "", status: str = "",
                 date_from: Optional[date] = None, date_to: Optional[date] = None, user: User = Depends(current_user),
                 db: Session = Depends(db_session)):
    """Results for the client (and their ERP): no end-customer data (no names, addresses, tracking numbers, notes, device
    contents) and none of our staff numbers. Serial / IMEI are the client's own device identifiers for claims."""
    rows = db.scalars(_filtered(user, client_code=client_code, return_id=return_id, task_id=task_id, work_order_id=work_order_id,
                                status=status, date_from=date_from, date_to=date_to)
                      .where(ReturnUnit.status != "cancelled").order_by(ReturnUnit.created_at).limit(20000)).all()
    counts = dict(db.execute(select(Photo.ref_id, func.count(Photo.id)).where(Photo.tenant_id == user.tenant_id, Photo.ref_type == "return_unit",
                                                                           Photo.ref_id.in_([u.id for u in rows] or [""]))
                             .group_by(Photo.ref_id)).all()) if rows else {}
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([label for _, label in EXPORT_COLUMNS])
    for u in rows:
        sop = _json(u.sop_revision_json, None) or {}
        values = {**as_dict(u), "parent_no": _parent_no(db, u), "photo_count": counts.get(u.id, 0),
                  "sop": f"{sop.get('code', '')} 第 {sop.get('no', '')} 版" if sop else "",
                  "use_state": G.USE_STATES.get(u.use_state, u.use_state), "lock_state": G.LOCK_STATES.get(u.lock_state, u.lock_state),
                  "function_result": G.FUNCTION_RESULTS.get(u.function_result, u.function_result),
                  "battery_state": G.BATTERY_STATES.get(u.battery_state, u.battery_state), "data_state": G.DATA_STATES.get(u.data_state, u.data_state),
                  "disposition": G.DISPOSITIONS.get(u.disposition, u.disposition),
                  "disposition_status": DISPOSITION_STATUS_LABELS.get(u.disposition_status, u.disposition_status),
                  "waste_decision": {"product": "产品", "waste": "废物"}.get(u.waste_decision, ""), "status": STATUS_LABELS.get(u.status, u.status),
                  "espr_exemption": G.ESPR_EXEMPTIONS.get(u.espr_exemption, u.espr_exemption),
                  "accessories_complete": "" if u.accessories_complete is None else ("是" if u.accessories_complete else "否"),
                  "warranty_repair": "是" if u.warranty_repair else "否"}
        writer.writerow([main.csv_safe_cell("" if values.get(k) is None else values.get(k)) for k, _ in EXPORT_COLUMNS])
    name = f"return-units-{utcnow():%Y%m%d}.csv"
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


TRAIL_COLUMNS = ["单件号", "退货单号 / 工单号", "货主", "包裹签收时间", "单件登记时间", "步骤", "步骤名称", "时间", "工号", "照片（类型:SHA-256）",
                 "SOP 修订 id", "SOP 修订", "结果", "内部说明"]


@router.get("/return-units/trail.csv")
def export_trail(client_code: str = "", return_id: str = "", task_id: str = "", date_from: Optional[date] = None,
                 date_to: Optional[date] = None, sample: int = 0, user: User = Depends(require_roles("admin")),
                 db: Session = Depends(db_session)):
    """Weekly audit sample (R1: 20 units a week): one row per trail event of the units registered in the date range
    (client / return / task filters), with the step, time, operator's employee number, the photos' SHA-256 and the SOP
    revision of that event. sample = N picks N units at random. Admin only (it has employee numbers); free-text notes are
    not exported."""
    import random
    units = list(db.scalars(_filtered(user, client_code=client_code, return_id=return_id, task_id=task_id, date_from=date_from,
                                      date_to=date_to).order_by(ReturnUnit.created_at, ReturnUnit.unit_no).limit(20000)).all())
    if sample and 0 < sample < len(units):
        units = sorted(random.sample(units, min(sample, 500)), key=lambda u: (u.created_at, u.unit_no))
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(TRAIL_COLUMNS)
    by_id = {u.id: u for u in units}
    ids, events = list(by_id), []
    for i in range(0, len(ids), 500):  # bounded IN lists (SQLite / PostgreSQL parameter limits)
        events += db.scalars(select(ReturnUnitEvent).where(ReturnUnitEvent.tenant_id == user.tenant_id,
                                                           ReturnUnitEvent.unit_id.in_(ids[i:i + 500]))
                             .order_by(ReturnUnitEvent.created_at, ReturnUnitEvent.id)).all()
    parcel: dict[str, Optional[datetime]] = {}
    order = {u.id: i for i, u in enumerate(units)}
    for e in sorted(events, key=lambda e: order.get(e.unit_id, 0)):
        u = by_id[e.unit_id]
        if u.id not in parcel:
            parcel[u.id] = parcel_received_at(db, u)
        sop = _json(u.sop_revision_json, None) or {}
        rev_id = e.sop_revision_id or str(sop.get("id") or "")
        photos = " ".join(f"{p.get('kind', '')}:{p.get('sha256', '')}" for p in _json(e.photos_json, []) if isinstance(p, dict))
        values = [u.unit_no, _parent_no(db, u), u.client_code, _iso(parcel[u.id]) or "", _iso(u.created_at) or "", e.step,
                  STEP_LABELS.get(e.step, e.step), _iso(e.created_at) or "", e.actor_employee_no or "", photos, rev_id,
                  f"{sop.get('code', '')} 第 {sop.get('no', '')} 版" if sop and rev_id == str(sop.get("id") or "") else "",
                  e.detail or "", e.staff_note or ""]
        writer.writerow([main.csv_safe_cell(v) for v in values])
    name = f"return-units-trail-{utcnow():%Y%m%d}.csv"
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/return-units/{unit_id}/requirements")
def unit_requirements(unit_id: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """What the next steps of this unit need (as the server will check): photos per step, test / video required,
    dispositions allowed for its grade, which of them need the client's approval."""
    from ext.photos import LABELS, VIDEO_KINDS
    unit = _unit(db, user, unit_id)
    cont = _standard(db, unit)
    have = _kinds(db, user.tenant_id, "return_unit", unit.id)

    def items(kinds: list[str]) -> list[dict]:
        return [{"kind": k, "label": LABELS.get(k, k), "video": k in VIDEO_KINDS, "done": k in have} for k in dict.fromkeys(kinds)]

    need, why = G.needs_function_test(cont, use_state=unit.use_state, category=unit.category, value_minor=unit.declared_value_minor,
                                      reason=unit.return_reason)
    gdef = G.grade_def(cont, unit.grade) if unit.grade else None
    allowed = (gdef or {}).get("allowed_dispositions") or []
    battery = unit.status == "battery_quarantine"
    if battery:
        allowed = list(BATTERY_DISPOSITIONS)
    standard = db.get(GradeStandard, unit.grade_standard_id) if unit.grade_standard_id else None
    checks = sop_checks(db, unit)
    return {"unit_no": unit.unit_no, "status": unit.status, "status_label": STATUS_LABELS.get(unit.status, unit.status),
            "standard": {"id": unit.grade_standard_id, "version": unit.grade_standard_version, "name": standard.name if standard else ""},
            "photos": {"inspect": items(_inspect_set(cont, unit)), "test": items(G.required(cont, "test")),
                       "grade": items(G.required(cont, "grade")), "battery": items(G.required(cont, "battery")),
                       "process": {a: items(G.required(cont, "process", a)) for a in G.PROCESS_ACTIONS},
                       "release": {d: items(G.required(cont, "release", d)) for d in G.DISPOSITIONS if G.required(cont, "release", d)}},
            "test_required": need, "test_reason": why,
            "video_required": G.video_required(cont, use_state=unit.use_state, value_minor=unit.declared_value_minor),
            "grades": [{"code": g["code"], "name": g["name"], "sellable": g.get("sellable", False)} for g in cont["grades"]],
            "allowed_dispositions": [{"code": d, "label": G.DISPOSITIONS.get(d, d), "approval": G.needs_approval(cont, d),
                                      "blocked": _disposition_problem(unit, cont, d, battery=battery)[1] if (gdef or battery) else ""}
                                     for d in allowed],
            "default_disposition": G.default_disposition(cont, gdef, unit.use_state) if gdef else "",
            "handover_required": list(G.LEAVING_DISPOSITIONS), "channel": G.channel_for(cont, unit.use_state) if unit.use_state else {},
            "data_required": G.has_storage(cont, unit.category, unit.imei), "data_problem": _data_problem(unit, cont, battery=battery),
            "lock_check_required": G.lock_check_needed(cont, unit.category, unit.imei, unit.use_state),
            "sop_checks": checks, "sop_checks_required": bool(checks),
            "espr_category": unit.category in G.ESPR_CATEGORIES,
            # quarantined / packed lithium unit: evidence, process and release (handover) by BATTERY holders only
            "battery_qualification_required": battery_unit(unit)}


@router.get("/return-units/{unit_id}/sop")
def unit_sop(unit_id: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """The SOP steps for this unit (contract C2): the revision frozen on the unit, with its steps when HR's snapshot holds it
    (snapshot key sop_revisions = the current published revision of every bound SOP). When HR has published a newer
    revision since, its steps are shown with a note; an older HR that sends no steps gives revision None."""
    unit = _unit(db, user, unit_id)
    frozen, current, same = _sop_revision(db, unit)
    if not frozen:
        return {"frozen": None, "revision": None, "same_revision": None, "note": "这件没有冻结 SOP 修订（工单或任务上没有）"}
    note = "" if same else (f"这件按 {frozen.get('code')} 第 {frozen.get('no')} 版做；HR 现在发布的是第 {current.get('revision_no')} 版，"
                            "下面是新版的步骤，和工单上的版本不一样时问组长" if current else "HR 还没有下发这个 SOP 的步骤，请看纸面 SOP 或问组长")
    return {"frozen": frozen, "revision": current, "same_revision": bool(same), "note": note}


@router.get("/return-units/{unit_id}")
def get_unit(unit_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    unit = _unit(db, user, unit_id)
    return unit_dict(db, unit, for_client=user.role == "client", detail=True)


# ── used by ext/returns.py ───────────────────────────────────────────────────

def record_legacy_units(db: Session, user: User, row: ReturnOrder, sku: SKU, quantity: int, grade: str, disposition: str, *,
                        stock_state: str, location_id: Optional[str], lot_code: str, putaway_task_id: Optional[str],
                        use_state: str = "", standard: Optional[GradeStandard] = None, note: str = "") -> list[ReturnUnit]:
    """The old POST /returns/{id}/inspect (SKU + grade + quantity) keeps working for returns outside a work package; for
    traceability it leaves one ReturnUnit per inspected piece (no serial) with the use state and channel. Their work events
    and fees stay those of the old path. The units are closed (released), except 退回货主: those wait (dispositioned, or
    awaiting the client's approver when the standard asks for one) until each piece is released with a handover reference
    (POST /return-units/{id}/release), which books it out of the quarantine lot (退回货主出库) — it never sits on hold as
    stock that could be released (UWG); the return is completed after that."""
    from ext.returns import GRADES
    wo = db.scalar(select(WorkOrder).where(WorkOrder.tenant_id == user.tenant_id, WorkOrder.return_order_id == row.id)
                   .order_by(WorkOrder.received_at.desc()).limit(1))
    from ext.hrjobs import sop_revision_out
    sop = sop_revision_out(_json(wo.sop_revision_json, None)) if wo else None
    cont = G.content(standard) if standard is not None else None
    channel = G.channel_for(cont, use_state) if cont and use_state else {}
    leaving = disposition == "return_to_client"
    approval = leaving and cont is not None and G.needs_approval(cont, disposition)
    emp = user.employee_no or ""
    now, units = utcnow(), []
    for _ in range(quantity):
        unit = ReturnUnit(tenant_id=user.tenant_id, unit_no=unit_no(), mode="A", return_id=row.id, work_order_id=wo.id if wo else None,
                          work_package_code=(wo.work_package_code or "") if wo else "", client_code=row.client_code, sku_id=sku.id,
                          sku=sku.sku, grade=grade, grade_label=f"{grade} {GRADES.get(grade, '')}".strip(),
                          grade_sellable=grade not in G.NEVER_SELLABLE_GRADES, disposition=disposition,
                          disposition_status=("awaiting_approval" if approval else "proposed") if leaving else "done",
                          status="dispositioned" if leaving else "released", legacy=True, stock_state=stock_state,
                          stock_location_id=location_id, stock_lot_code=lot_code,
                          putaway_task_id=putaway_task_id, sop_revision_json=json.dumps(sop, ensure_ascii=False) if sop else None,
                          use_state=use_state, channel=channel.get("channel", ""), channel_label=channel.get("label", ""),
                          grade_standard_id=standard.id if standard is not None else None,
                          grade_standard_version=standard.version if standard is not None else 0,
                          received_by=emp, inspected_by=emp, inspected_at=now, graded_by=emp, graded_at=now, dispositioned_by=emp,
                          dispositioned_at=now, dispositioned_by_id=user.id, released_by="" if leaving else emp,
                          released_at=None if leaving else now, created_by=user.id)
        db.add(unit)
        db.flush()
        _event(db, user, unit, "legacy_inspect", f"按旧的退货鉴定（SKU + 等级 + 数量）记录：等级 {grade}，"
               f"{G.USE_STATES.get(use_state, '使用状态未记')}，处置 {G.DISPOSITIONS.get(disposition, disposition)}；没有序列号"
               + ("；冻结在隔离位，逐件放行（填交接单号）时出库" if leaving else "") + (f"；{note}" if note else ""))
        if approval:
            _ask_approval(db, user, unit, f"{unit.unit_no}（{unit.sku}，等级 {grade}，快速质检）建议「{G.DISPOSITIONS[disposition]}」，"
                          "等客户审批：" + reason_summary(unit))
        units.append(unit)
    return units


def open_units(db: Session, return_id: str) -> list[ReturnUnit]:
    return list(db.scalars(select(ReturnUnit).where(ReturnUnit.return_id == return_id, ReturnUnit.status.not_in(CLOSED))
                           .order_by(ReturnUnit.created_at)).all())


def units_charged_per_step(db: Session, tenant_id: str, return_id: str) -> int:
    """Units of this return that were charged any core step (return_inspect / return_grade / return_photo / return_video, and
    return_test from before it left the WMS): they are left out of return_unit, so no unit pays both."""
    ids = db.scalars(select(ReturnUnit.id).where(ReturnUnit.return_id == return_id, ReturnUnit.status != "cancelled")).all()
    if not ids:
        return 0
    return int(db.scalar(select(func.count(func.distinct(FeeEntry.ref_id))).where(
        FeeEntry.tenant_id == tenant_id, FeeEntry.ref_type == "return_unit", FeeEntry.ref_id.in_(ids),
        FeeEntry.fee_code.in_(CORE_FEE_CODES), FeeEntry.status == "posted", FeeEntry.amount_minor > 0)) or 0)


def task_open_units_message(db: Session, task: WorkTask) -> str:
    """'' when the mode B task may be completed; else the Chinese reason listing the open units (main.py transition)."""
    pending = list(db.scalars(select(ReturnUnit).where(ReturnUnit.tenant_id == task.tenant_id, ReturnUnit.task_id == task.id,
                                                       ReturnUnit.status.not_in(CLOSED)).order_by(ReturnUnit.created_at)).all())
    if not pending:
        return ""
    listed = "、".join(f"{u.unit_no}（{STATUS_LABELS.get(u.status, u.status)}）" for u in pending[:10])
    return (f"作业任务还有 {len(pending)} 件没处理完，不能完成：{listed}" + ("……" if len(pending) > 10 else "")
            + "。逐件处理完（放行、取消或进维修队列）再完成；等客户审批的请催客户，锂电隔离的由持证的人处理")


def units_summary_for(db: Session, return_id: str) -> dict:
    rows = list(db.scalars(select(ReturnUnit).where(ReturnUnit.return_id == return_id, ReturnUnit.status != "cancelled")).all())
    s = _summary(db, rows)
    return {k: s[k] for k in ("total", "by_grade", "by_disposition", "by_use_state")}
