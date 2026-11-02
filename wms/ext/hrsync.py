"""HR → WMS 下发通道 (P0-8) and the WMS-side qualification gate (P0-4 WMS 侧门禁) of
docs/WMS作业中枢与仓库方系统对接方案.md (3.4, 3.6, 四, 七).

Downlink. Every integration round (ext/monitor.run_integrations_once, about once a minute) a paired warehouse
(tenant.hr_url + the ingest key from the 对接码) pulls GET {hr}/api/v1/wms/downlink with that key and If-None-Match:
"<version it has>". 304 = unchanged (the snapshot is confirmed as current); 200 = a new version: it is stored
(HrSnapshot, the last KEEP_SNAPSHOTS versions are kept) and HR's 工单映射 replace this warehouse's source='hr_snapshot'
WorkOrderMapping rows (ext.workorders.apply_hr_mapping_snapshot; local rows are never touched). The snapshot holds
work packages (code, delivery model, validity, required skills, SOP revision), mappings, qualifications (emp_no → skill
codes / levels / expiry, allowed packages, delivery models) and the dispatch lists of open HR jobs — no names, no SKUs.
Contract C2: newer HR versions add sop_revisions (the current revision of every bound SOP, with its steps); only the
agreed keys are stored, a snapshot without them works as before, and GET /api/v2/hr-sync/sop-revisions/{id} serves the
steps of one revision to the PDA (also from an older kept snapshot when HR has published a newer revision since).

Staleness. When the last snapshot HR confirmed is older than HrSyncState.max_age_hours (default 6, 1–72) — or a paired
warehouse has none yet — the exception centre gets one critical 'hr_snapshot_stale' exception (closed automatically by
the next good pull) and every qualification-gated action is refused.

Gate. gate(db, tenant, employee_no, work_package_code, task_type) decides whether that person may do work of that work
package now. Applied to: /api/v1/tasks/{id}/transition (accept / start: the worker, or for an admin the task's assignee;
complete: the worker, who is then stamped as the assignee of a task an admin started unassigned), /api/v1/scans whose
doc_ref is a work-package task or a document released from a work order of a work package (RMA / tracking no, ASN no,
VAS no, the owner's document no), the worker steps on documents released from such a work order — returns receive /
inspect / complete (ext/returns.py), VAS start / complete (ext/vas.py), inbound arrive / receive (also what
receive-carton books through) / finish / putaway (ext/inbound.py) — and the work-order release path where an aueg task
is assigned to the worker the owner named (ext/workorders.py: the name is kept only when HR's model of the package is
aueg, and a refused name is dropped, the task stays unassigned). Admins (supervisors) on documents keep today's
behaviour. Rules, in order:
  1. no work package → today's behaviour (no gate); a warehouse that was never paired and has no snapshot → no gate;
  2. snapshot stale → refused;
  3. the work package must be in the snapshot and valid today;
  4. the employee must be in the snapshot's qualifications;
  5. aueg packages only for staff whose delivery_models include aueg; nobody whose delivery_models include aueg on a
     werkvertrag / dienstvertrag package (AÜG: no leased worker on a Werkvertrag package, no mixing) — checked before
     the placement so the refusal names the AÜG reason;
  5b. the package must be in the employee's allowed_packages (an active placement in HR);
  6. every required skill (package-wide + the operation's, the higher minimum wins) at the minimum level and not expired
     by the warehouse's own clock (the snapshot may be hours old);
  7. if HR dispatched the job (dispatch list matched by external_ref) to named people, the employee must be one of them.
     The refs matched are the ones the job push gives HR (ext.hrjobs.hr_job_ref / hr_ref: wms:{仓}:ext:{系统}:{单号},
     hashed when longer than HR's 120 characters, else wms:{仓}:{kind}:{id}) plus the WorkTask's own external_ref.
A refusal is HTTP 403 with the Chinese reason, one 'qualification_refused' exception per person / document / reason / day
(attempts counted) and a WorkOrderEvent for every attempt (指令留痕)."""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import main
from main import Tenant, User, WorkTask, db_session, require_roles, utcnow
from ext.common import raise_exception
from ext.models import (ExternalSystem, HrSnapshot, HrSyncState, InboundOrder, ReturnOrder, VasOrder, WmsException, WorkOrder,
                        WorkOrderEvent)

log = logging.getLogger("wms.hrsync")
router = APIRouter(prefix="/api/v2", tags=["wms hr downlink & qualification gate"])

WAREHOUSE_TZ = ZoneInfo("Europe/Berlin")
DEFAULT_MAX_AGE_HOURS = 6
MAX_AGE_RANGE = (1, 72)
PULL_INTERVAL_SECONDS = 50     # at most one pull per integration round
KEEP_SNAPSHOTS = 10
HTTP_TIMEOUT = 15
STALE_KEY = "hr-snapshot-stale"
DOWNLINK_PATH = "/api/v1/wms/downlink"
DELIVERY_SHORT = {"werkvertrag": "承揽", "dienstvertrag": "服务合同", "aueg": "派遣"}
CONTEXT_LABELS = {"task_accept": "接任务", "task_start": "开工", "task_complete": "完成任务", "scan": "扫码",
                  "return_receive": "退货收货", "return_inspect": "退货鉴定", "return_complete": "退货完成",
                  "vas_start": "增值服务开工", "vas_complete": "增值服务完成", "inbound_arrive": "到货登记",
                  "inbound_receive": "收货", "inbound_finish": "收货完成", "inbound_putaway": "上架",
                  "assign": "按仓库方指定派人", "check": "校验"}
TASK_CONTEXTS = {"accepted": "task_accept", "in_progress": "task_start", "completed": "task_complete"}
REASONS = {"ok": "通过", "no_work_package": "不属于工作包", "gate_inactive": "未对接 HR", "hr_snapshot_stale": "HR 快照过期",
           "no_employee_no": "账号没有工号", "package_unknown": "工作包不在快照里", "package_not_valid": "工作包不在有效期",
           "not_in_snapshot": "不在本仓人员名单", "not_placed": "没有安排在这个工作包", "not_leased": "不是派遣员工",
           "leased_worker": "派遣员工不能做承揽 / 服务合同", "skill_missing": "缺少技能", "skill_level": "技能等级不够",
           "skill_expired": "技能评定已到期", "not_dispatched": "不在 HR 派工名单"}

try:  # exception-centre labels for the categories raised here
    from ext.monitor import CATEGORY_LABELS
    CATEGORY_LABELS.update({"qualification_refused": "资质门禁拒绝", "hr_snapshot_stale": "HR 资质快照过期"})
except ImportError:  # pragma: no cover
    pass

_CACHE: dict[str, tuple[str, dict]] = {}  # tenant id → (version, parsed payload) of the current snapshot


# ── state and snapshot access ────────────────────────────────────────────────

def paired(tenant: Tenant) -> bool:
    return bool(tenant.hr_url and tenant.erp_key_ciphertext)


def downlink_url(tenant: Tenant) -> str:
    return main.hr_base_url(tenant) + DOWNLINK_PATH if tenant.hr_url else ""


def sync_state(db: Session, tenant_id: str, *, create: bool = True) -> Optional[HrSyncState]:
    row = db.scalar(select(HrSyncState).where(HrSyncState.tenant_id == tenant_id))
    if row is None and create:
        row = HrSyncState(tenant_id=tenant_id, max_age_hours=DEFAULT_MAX_AGE_HOURS)
        db.add(row)
        db.flush()
    return row


def current_snapshot(db: Session, tenant_id: str) -> Optional[HrSnapshot]:
    state = sync_state(db, tenant_id, create=False)
    if state and state.current_version:
        row = db.scalar(select(HrSnapshot).where(HrSnapshot.tenant_id == tenant_id, HrSnapshot.version == state.current_version))
        if row is not None:
            return row
    return db.scalar(select(HrSnapshot).where(HrSnapshot.tenant_id == tenant_id).order_by(HrSnapshot.confirmed_at.desc()).limit(1))


def snapshot_payload(snap: Optional[HrSnapshot]) -> dict:
    if snap is None:
        return {}
    hit = _CACHE.get(snap.tenant_id)
    if hit and hit[0] == snap.version:
        return hit[1]
    try:
        data = json.loads(snap.payload_json or "{}")
    except ValueError:
        data = {}
    _CACHE[snap.tenant_id] = (snap.version, data)
    return data


def _now(now: Optional[datetime]) -> datetime:
    return main.as_utc(now) if now else utcnow()


def local_day(now: Optional[datetime] = None) -> date:
    return _now(now).astimezone(WAREHOUSE_TZ).date()


def _iso(value: Optional[datetime]) -> Optional[str]:
    return main.as_utc(value).isoformat() if value else None


def snapshot_status(db: Session, tenant: Tenant, now: Optional[datetime] = None) -> dict:
    """Is the gate active, and is the snapshot fresh enough? Read only."""
    now = _now(now)
    state = sync_state(db, tenant.id, create=False)
    snap = current_snapshot(db, tenant.id)
    max_age = int(state.max_age_hours) if state and state.max_age_hours else DEFAULT_MAX_AGE_HOURS
    confirmed = main.as_utc(snap.confirmed_at) if snap else None
    age = round((now - confirmed).total_seconds() / 3600, 2) if confirmed else None
    active = paired(tenant) or snap is not None
    stale = active and (snap is None or age > max_age)
    return {"gate_active": active, "paired": paired(tenant), "version": snap.version if snap else None,
            "fetched_at": _iso(snap.fetched_at) if snap else None, "confirmed_at": _iso(confirmed),
            "generated_at": _iso(snap.generated_at) if snap else None, "age_hours": age, "max_age_hours": max_age, "stale": stale,
            "last_attempt_at": _iso(state.last_attempt_at) if state else None, "last_success_at": _iso(state.last_success_at) if state else None,
            "last_status": state.last_status if state else "", "last_error": state.last_error if state else ""}


def _stale_message(status: dict) -> str:
    head = (f"HR 资质快照已经 {status['age_hours']:.1f} 小时没有更新（上限 {status['max_age_hours']} 小时）"
            if status["age_hours"] is not None else "这个仓库还没有收到 HR 的资质快照")
    tail = f" 上次错误：{status['last_error']}" if status.get("last_error") else ""
    return (head + "：需要资质的作业（工作包任务的接单 / 开工 / 完成 / 扫码，工单放行的退货、入库、增值服务，按仓库方指定派人）暂停，"
            "直到重新拿到 HR 的快照。"
            "检查「系统设置 → 对接 HR 系统」是否已连接、HR 能否访问；恢复后自动解除。" + tail)


def check_stale(db: Session, tenant: Tenant, now: Optional[datetime] = None) -> bool:
    """Open / refresh the one 'hr_snapshot_stale' exception while stale, resolve it when fresh again. Caller commits."""
    status = snapshot_status(db, tenant, now)
    row = db.scalar(select(WmsException).where(WmsException.tenant_id == tenant.id, WmsException.dedupe_key == STALE_KEY))
    if status["stale"]:
        msg = _stale_message(status)
        if row is None:
            raise_exception(db, tenant.id, "hr_snapshot_stale", msg, dedupe_key=STALE_KEY, ref_type="hr_snapshot",
                            ref_no=status["version"] or "", severity="critical")
        else:
            row.message = msg[:4000]
            if row.status != "open":
                row.status, row.resolution, row.resolved_at, row.resolved_by = "open", "", None, ""
        return True
    if row is not None and row.status == "open":
        row.status, row.resolution, row.resolved_at = "resolved", f"已重新收到 HR 快照（版本 {status['version']}），自动解除", utcnow()
    return False


# ── pull and store ───────────────────────────────────────────────────────────

def _failed(state: HrSyncState, message: str) -> dict:
    state.last_status, state.last_error = "error", message[:2000]
    log.warning("HR snapshot pull failed: %s", message[:300])
    return {"status": "error", "error": message}


def _parse_time(value: Any) -> Optional[datetime]:
    try:
        return main.as_utc(datetime.fromisoformat(str(value).replace("Z", "+00:00"))) if value else None
    except ValueError:
        return None


def validate_payload(tenant: Tenant, payload: Any) -> Optional[str]:
    """Why HR's answer cannot be used (Chinese), or None."""
    if not isinstance(payload, dict) or not isinstance(payload.get("version"), str) or not payload["version"].strip():
        return "HR 下发的快照格式不对（没有版本号）"
    if len(payload["version"]) > 64:
        return "HR 下发的快照版本号过长"
    for key, kind in (("work_packages", list), ("mappings", list), ("qualifications", dict), ("dispatch", list)):
        if not isinstance(payload.get(key, kind()), kind):
            return f"HR 下发的快照格式不对（{key}）"
    ours, theirs = (tenant.erp_warehouse_code or "").strip().upper(), str(payload.get("warehouse_code") or "").strip().upper()
    if ours and theirs and ours != theirs:
        return f"HR 下发的是仓库 {theirs} 的快照，本仓对接的是 {ours}：请在 HR 里检查这个 WMS 对应的仓库，重新生成对接码"
    return None


# ── SOP steps in the snapshot (contract C2) ──────────────────────────────────
# HR adds "sop_revisions": the current published revision of every SOP bound to a work package or operation type used
# here, as {id, sop_code, revision_no, version_label, title, sha256, change_class, steps: [{key, title, how, checks,
# evidence}], summary}. Only these keys are kept (never names, files or acknowledgements, even if an HR version sent
# them); an entry without id or SOP code is dropped. A snapshot without the key (older HR) keeps working, and a broken
# value never fails the snapshot: qualifications and gates matter more than SOP texts.
SOP_MAX_REVISIONS, SOP_MAX_STEPS, SOP_MAX_ITEMS = 300, 80, 30
SOP_TEXT_CHARS, SOP_SUMMARY_CHARS, SOP_ITEM_CHARS = 4000, 1500, 300


def _sop_text(value: Any, limit: int) -> str:
    return str(value).strip()[:limit] if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def _sop_items(value: Any) -> list[str]:
    items = value if isinstance(value, list) else [value] if isinstance(value, str) else []
    out = [_sop_text(x, SOP_ITEM_CHARS) for x in items]
    return [x for x in out if x][:SOP_MAX_ITEMS]


def clean_sop_revision(raw: Any) -> Optional[dict]:
    """One C2 entry with the agreed keys only, or None when it has no id / SOP code."""
    if not isinstance(raw, dict) or raw.get("id") in (None, "") or isinstance(raw.get("id"), (dict, list, bool)):
        return None
    code = _sop_text(raw.get("sop_code"), 60)
    if not code:
        return None
    steps = []
    for i, s in enumerate(x for x in (raw.get("steps") if isinstance(raw.get("steps"), list) else []) if isinstance(x, dict)):
        if i >= SOP_MAX_STEPS:
            break
        steps.append({"key": _sop_text(s.get("key"), 60) or f"step-{i + 1}", "title": _sop_text(s.get("title"), 200),
                      "how": _sop_text(s.get("how"), SOP_TEXT_CHARS), "checks": _sop_items(s.get("checks")),
                      "evidence": _sop_items(s.get("evidence"))})
    no = raw.get("revision_no")
    return {"id": raw["id"] if isinstance(raw["id"], int) else _sop_text(raw["id"], 64), "sop_code": code,
            "revision_no": no if isinstance(no, int) and not isinstance(no, bool) else _sop_text(no, 20),
            "version_label": _sop_text(raw.get("version_label"), 40), "title": _sop_text(raw.get("title"), 300),
            "sha256": _sop_text(raw.get("sha256"), 128), "change_class": _sop_text(raw.get("change_class"), 20),
            "steps": steps, "summary": _sop_text(raw.get("summary"), SOP_SUMMARY_CHARS)}


def clean_sop_revisions(raw: Any) -> tuple[list[dict], int]:
    """(entries kept, entries dropped) of the snapshot's sop_revisions."""
    if raw is None:
        return [], 0
    if not isinstance(raw, list):
        return [], 1
    out = [x for x in (clean_sop_revision(r) for r in raw[:SOP_MAX_REVISIONS]) if x is not None]
    return out, len(raw) - len(out)


def store_snapshot(db: Session, tenant: Tenant, payload: dict, *, now: Optional[datetime] = None) -> dict:
    """Store a snapshot HR sent (200) and, when its version is new here, apply HR's 工单映射. Caller commits."""
    now = _now(now)
    state = sync_state(db, tenant.id)
    problem = validate_payload(tenant, payload)
    if problem:
        return _failed(state, problem)
    sop_dropped = 0
    if "sop_revisions" in payload:  # C2: keep the agreed keys only; an older HR sends no such key
        revisions, sop_dropped = clean_sop_revisions(payload.get("sop_revisions"))
        payload = {**payload, "sop_revisions": revisions}
    version = payload["version"].strip()
    row = db.scalar(select(HrSnapshot).where(HrSnapshot.tenant_id == tenant.id, HrSnapshot.version == version))
    if row is None:
        row = HrSnapshot(tenant_id=tenant.id, version=version, fetched_at=now)
        db.add(row)
    row.payload_json = json.dumps(payload, ensure_ascii=False)
    row.generated_at, row.confirmed_at = _parse_time(payload.get("generated_at")), now
    counts = {"work_packages": len(payload.get("work_packages") or []), "mappings": len(payload.get("mappings") or []),
              "employees": len(payload.get("qualifications") or {}), "dispatch_jobs": len(payload.get("dispatch") or [])}
    if "sop_revisions" in payload:
        counts["sop_revisions"] = len(payload["sop_revisions"])
    if sop_dropped:
        counts["sop_revisions_dropped"] = sop_dropped
    applied = None
    if state.current_version != version:
        from ext.workorders import apply_hr_mapping_snapshot
        applied = apply_hr_mapping_snapshot(db, tenant.id, payload.get("mappings") or [], version)
        row.summary_json = json.dumps({**counts, "mapping_result": applied}, ensure_ascii=False)
    elif not row.summary_json or row.summary_json == "{}":
        row.summary_json = json.dumps(counts, ensure_ascii=False)
    state.current_version, state.last_success_at = version, now
    state.last_status, state.last_error = "updated", ""
    db.flush()
    _CACHE.pop(tenant.id, None)
    old = db.scalars(select(HrSnapshot).where(HrSnapshot.tenant_id == tenant.id).order_by(HrSnapshot.confirmed_at.desc())
                     .offset(KEEP_SNAPSHOTS)).all()
    for x in old:
        db.delete(x)
    return {"status": "updated", "version": version, "counts": counts, "mapping_result": applied}


def pull_snapshot(db: Session, tenant: Tenant, *, now: Optional[datetime] = None, force: bool = False) -> dict:
    """One pull of HR's downlink (ETag-aware). Never raises; the outcome is kept in HrSyncState. Caller commits."""
    now = _now(now)
    state = sync_state(db, tenant.id)
    if not paired(tenant):
        state.last_status = "not_paired"
        return {"status": "not_paired"}
    if not force and state.last_attempt_at and now - main.as_utc(state.last_attempt_at) < timedelta(seconds=PULL_INTERVAL_SECONDS):
        return {"status": "skipped", "reason": "pulled recently"}
    state.last_attempt_at = now
    current = current_snapshot(db, tenant.id)
    try:
        headers = {"X-API-Key": main.decrypt_key(tenant.erp_key_ciphertext), "Accept": "application/json"}
    except Exception as exc:  # a key encrypted with another WMS_ENCRYPTION_KEY
        return _failed(state, f"推送密钥无法解密（{type(exc).__name__}）：请重新粘贴 HR 的对接码")
    if current is not None:
        headers["If-None-Match"] = f'"{current.version}"'
    try:
        response = httpx.get(downlink_url(tenant), headers=headers, timeout=HTTP_TIMEOUT)
    except Exception as exc:
        return _failed(state, f"连不上 HR（{main.hr_base_url(tenant)}）：{type(exc).__name__}: {str(exc)[:200]}")
    if response.status_code == 304 and current is not None:
        current.confirmed_at = now
        state.current_version, state.last_success_at, state.last_status, state.last_error = current.version, now, "not_modified", ""
        return {"status": "not_modified", "version": current.version}
    if response.status_code >= 300:
        try:
            detail = str(response.json().get("detail") or "")
        except Exception:
            detail = str(response.text or "")[:200]
        return _failed(state, f"HR 拒绝了下发请求（{response.status_code}）{('：' + detail) if detail else ''}")
    try:
        payload = response.json()
    except Exception:
        return _failed(state, "HR 的回答不是 JSON")
    return store_snapshot(db, tenant, payload, now=now)


def sync_round(db: Session, tenant: Tenant, now: Optional[datetime] = None) -> dict:
    """Integration-round job: pull when paired, then open / close the stale exception. Never raises."""
    try:
        result = pull_snapshot(db, tenant, now=now)
        if snapshot_status(db, tenant, now)["gate_active"]:
            check_stale(db, tenant, now)
        db.commit()
        return result
    except Exception as exc:  # one failing job must not stop the integration round
        db.rollback()
        from ext.workorders import _is_deadlock
        if isinstance(exc, OperationalError) and _is_deadlock(exc):  # the remap met an accept: nothing kept, next round pulls again
            log.warning("HR snapshot not applied (deadlock with an accept or a mapping edit), retried next round: %s", str(exc.orig)[:200])
            return {"status": "retry", "error": "有人同时在接单或改映射，下一轮自动重试"}
        message = f"{type(exc).__name__}: {str(exc)[:300]}"
        print(f"WMS HR snapshot sync failed: {message}")
        try:
            state = sync_state(db, tenant.id)
            state.last_status, state.last_error = "error", f"处理 HR 快照时出错：{message}"[:2000]
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
        return {"status": "error", "error": message}


# ── the gate ─────────────────────────────────────────────────────────────────

def _date(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def required_skills(snap: dict, package: dict, work_package_code: str, task_type: str = "", operation_code: Optional[str] = None) -> dict[str, int]:
    """{skill code: min level}: package-wide requirements plus the operation's (operation_skills of the package; without an
    operation code, those of every HR mapping row of the package and task type). The higher minimum wins."""
    req: dict[str, int] = {}

    def add(items: Iterable[dict]) -> None:
        for x in items or []:
            if isinstance(x, dict) and x.get("code"):
                req[x["code"]] = max(req.get(x["code"], 0), int(x.get("min_level") or 0))

    add(package.get("required_skills") or [])
    if operation_code:
        add((package.get("operation_skills") or {}).get(operation_code) or [])
    else:
        for m in snap.get("mappings") or []:
            if m.get("work_package_code") == work_package_code and (not task_type or (m.get("task_type") or "") in (task_type, "")):
                add(m.get("required_skills") or [])
    return {k: v for k, v in req.items() if v > 0}


def gate(db: Session, tenant: Tenant, employee_no: Optional[str], work_package_code: Optional[str], task_type: str = "", *,
         operation_code: Optional[str] = None, refs: Iterable[str] = (), now: Optional[datetime] = None) -> dict:
    """May this employee do work of this work package now? → {allowed, reason, message, employee_no, work_package_code,
    task_type, operation_code, delivery_model, snapshot_version}. reason is a key of REASONS. Read only (except that a
    stale snapshot makes sure the stale exception is open)."""
    wp = (work_package_code or "").strip()
    emp = (employee_no or "").strip()
    out = {"employee_no": emp, "work_package_code": wp or None, "task_type": task_type or "", "operation_code": operation_code or None,
           "delivery_model": None, "snapshot_version": None}

    def done(allowed: bool, reason: str, message: str) -> dict:
        return {**out, "allowed": allowed, "reason": reason, "reason_label": REASONS.get(reason, reason), "message": message}

    if not wp:
        return done(True, "no_work_package", "不属于工作包：不做资质校验")
    status = snapshot_status(db, tenant, now)
    if not status["gate_active"]:
        return done(True, "gate_inactive", "本仓未对接 HR，资质门禁未启用（对接后自动启用）")
    if status["stale"]:
        check_stale(db, tenant, now)
        return done(False, "hr_snapshot_stale", _stale_message(status))
    snap = snapshot_payload(current_snapshot(db, tenant.id))
    out["snapshot_version"] = status["version"]
    names = snap.get("skill_names") or {}
    if not emp:
        return done(False, "no_employee_no", "这个账号没有工号：请管理员在用户里填上和 HR 一致的工号，否则不能做工作包的活")
    package = next((p for p in snap.get("work_packages") or [] if p.get("package_no") == wp), None)
    if package is None:
        return done(False, "package_unknown", f"工作包 {wp} 不在 HR 下发的本仓工作包里（未生效、已结束，或映射里的代码写错了）：请 HR 核对工作包和工单映射")
    model = package.get("delivery_model") or ""
    out["delivery_model"] = model
    label = f"工作包 {wp}（{DELIVERY_SHORT.get(model, model or '未知模式')}）"
    today = local_day(now)
    start, until = _date(package.get("valid_from")), _date(package.get("valid_until"))
    if (start and start > today) or (until and until < today):
        return done(False, "package_not_valid", f"{label}今天不在有效期内（{package.get('valid_from') or '—'} 至 {package.get('valid_until') or '—'}）")
    q = (snap.get("qualifications") or {}).get(emp)
    if not isinstance(q, dict):
        return done(False, "not_in_snapshot", f"工号 {emp} 不在 HR 下发的本仓人员名单里（不在这个仓库、今天没有在岗的驻场安排，或工号和 HR 不一致）：不能做{label}的活")
    models = set(q.get("delivery_models") or [])
    if model == "aueg" and "aueg" not in models:
        return done(False, "not_leased", f"{label}是派遣项目，只能由 Rental 579 派遣到这个项目的员工做；工号 {emp} 不是派遣员工")
    if model != "aueg" and "aueg" in models:
        return done(False, "leased_worker", f"工号 {emp} 是派遣员工（Rental 579），不能做{label}的活：承揽和服务合同由我方自己的员工完成，"
                                           "同一工作包不混用派遣和承揽人员（AÜG）。请调度员换人")
    if wp not in (q.get("allowed_packages") or []):
        return done(False, "not_placed", f"工号 {emp} 在 HR 里没有安排在{label}上（没有有效的入场安排）：请调度员换人，或请 HR 先做入场安排")
    levels, expiry = q.get("skills") or {}, q.get("skills_valid_until") or {}
    for code, min_level in sorted(required_skills(snap, package, wp, task_type, operation_code).items()):
        skill = f"「{names.get(code) or code}」" + (f"（{code}）" if names.get(code) else "")
        if code not in levels:
            return done(False, "skill_missing", f"工号 {emp} 没有{skill}的有效评定，{label}要求至少 L{min_level}")
        ends = _date(expiry.get(code))
        if ends and ends < today:
            return done(False, "skill_expired", f"工号 {emp} 的{skill}评定已在 {ends:%d.%m.%Y} 到期，{label}要求至少 L{min_level}：请 HR 重新评定")
        if int(levels.get(code) or 0) < min_level:
            return done(False, "skill_level", f"工号 {emp} 的{skill}只有 L{levels.get(code)}，{label}要求至少 L{min_level}")
    wanted = {r for r in refs if r}
    for job in snap.get("dispatch") or []:
        if wanted and job.get("external_ref") in wanted and job.get("emp_nos") and emp not in job["emp_nos"]:
            return done(False, "not_dispatched", f"作业 {job.get('job_no')} 在 HR 里已派给 {len(job['emp_nos'])} 人，工号 {emp} 不在派工名单里："
                                                 "请调度员在 HR「现场派工」里加人")
    return done(True, "ok", f"资质校验通过（{label}）")


_ATTEMPTS = re.compile(r" · 当天第 (\d+) 次$")


def log_refusal(db: Session, tenant_id: str, result: dict, *, context: str, ref_no: str = "", ref_type: str = "", ref_id: str = "",
                actor_id: str = "", work_order_id: Optional[str] = None, client_code: str = "") -> WmsException:
    """Exception centre (one per person / document / reason / day, attempts counted) + a WorkOrderEvent per attempt."""
    what = CONTEXT_LABELS.get(context, context)
    msg = f"{what}被资质门禁拒绝{('（' + ref_no + '）') if ref_no else ''}：{result['message']}"
    key = f"qual-refused:{result.get('employee_no') or '-'}:{ref_no or ref_id or result.get('work_package_code')}:{result['reason']}:{local_day()}"
    row = db.scalar(select(WmsException).where(WmsException.tenant_id == tenant_id, WmsException.dedupe_key == key[:200]))
    if row is None:
        row = raise_exception(db, tenant_id, "qualification_refused", msg, dedupe_key=key[:200], ref_type=ref_type, ref_id=ref_id,
                              ref_no=ref_no, severity="warning", client_code=client_code)
    else:
        m = _ATTEMPTS.search(row.message or "")
        row.message = (msg + f" · 当天第 {(int(m.group(1)) if m else 1) + 1} 次")[:4000]
        if row.status != "open":
            row.status, row.resolution, row.resolved_at, row.resolved_by = "open", "", None, ""
    db.add(WorkOrderEvent(tenant_id=tenant_id, work_order_id=work_order_id, ref_no=(ref_no or ref_id or "")[:160],
                          event="qualification_refused", detail=msg[:4000], actor_id=actor_id or ""))
    log.warning("qualification gate refused: tenant=%s context=%s ref=%s employee=%s reason=%s", tenant_id, context, ref_no,
                result.get("employee_no"), result["reason"])
    return row


def require_gate(db: Session, user: User, employee_no: Optional[str], work_package_code: Optional[str], task_type: str = "", *,
                 context: str, ref_no: str = "", ref_type: str = "", ref_id: str = "", operation_code: Optional[str] = None,
                 refs: Iterable[str] = (), work_order_id: Optional[str] = None, client_code: str = "") -> dict:
    """gate(); on refusal log it, commit the log and raise HTTP 403 with the reason. Call before changing anything."""
    tenant = db.get(Tenant, user.tenant_id)
    result = gate(db, tenant, employee_no, work_package_code, task_type, operation_code=operation_code, refs=refs)
    if result["allowed"]:
        return result
    log_refusal(db, user.tenant_id, result, context=context, ref_no=ref_no, ref_type=ref_type, ref_id=ref_id, actor_id=user.id,
                work_order_id=work_order_id, client_code=client_code)
    db.commit()
    raise HTTPException(403, result["message"])


# ── where the gate is applied ────────────────────────────────────────────────

def task_scope(task: WorkTask) -> dict:
    """work_package_code / task_type / operation_code / work_order_id / external system + doc no from a WorkTask payload."""
    try:
        payload = json.loads(task.payload or "{}")
    except ValueError:
        payload = {}
    payload = payload if isinstance(payload, dict) else {}
    ext = payload.get("external") if isinstance(payload.get("external"), dict) else {}
    return {"work_package_code": (payload.get("work_package_code") or "").strip() or None, "task_type": payload.get("task_type") or "",
            "operation_code": payload.get("operation_code") or None, "work_order_id": payload.get("work_order_id") or None,
            "system": ext.get("system") or "", "doc_no": ext.get("doc_no") or ""}


def _hr_refs(tenant: Optional[Tenant], system: str, doc_no: str) -> list[str]:
    """The ref HR knows a job of a released work order by: exactly what the job push sends (ext.hrjobs.hr_ref, the
    document number hashed when the ref would exceed HR's 120 characters), with the same warehouse code."""
    wh = (tenant.erp_warehouse_code or tenant.slug) if tenant else ""
    if not (wh and system and doc_no):
        return []
    from ext.hrjobs import hr_ref  # imported here: ext.hrjobs reads this module's snapshot
    return [hr_ref(wh, system, doc_no)]


def _hr_job_ref(db: Session, tenant: Optional[Tenant], kind: str, obj: Any) -> str:
    """The external_ref the job push gives HR for this WMS object (wms:{仓}:ext:{系统}:{单号} when a work order released it,
    else wms:{仓}:{kind}:{id}, e.g. a bulk-import / ERP WorkTask of a work package)."""
    if tenant is None:
        return ""
    from ext.hrjobs import hr_job_ref
    return hr_job_ref(db, tenant, kind, obj)


def _order_for(db: Session, tenant_id: str, column, obj_id: str) -> Optional[WorkOrder]:
    """The work order of a work package that released this internal object (newest version first), or None."""
    return db.scalar(select(WorkOrder).where(WorkOrder.tenant_id == tenant_id, column == obj_id,
                                             WorkOrder.work_package_code.is_not(None), WorkOrder.work_package_code != "")
                     .order_by(WorkOrder.received_at.desc()).limit(1))


def _gate_task_as(db: Session, user: User, task: WorkTask, subject: str, context: str) -> dict:
    scope = task_scope(task)
    tenant = db.get(Tenant, user.tenant_id)
    refs = [task.external_ref, *_hr_refs(tenant, scope["system"], scope["doc_no"]), _hr_job_ref(db, tenant, "task", task)]
    return require_gate(db, user, subject, scope["work_package_code"], scope["task_type"], operation_code=scope["operation_code"],
                        context=context, ref_no=task.external_ref, ref_type="task", ref_id=task.id, refs=refs,
                        work_order_id=scope["work_order_id"], client_code=task.client_code or "")


def _gate_order(db: Session, user: User, wo: WorkOrder, kind: str, obj: Any, *, context: str, ref_no: str,
                client_code: str = "") -> dict:
    """The worker on a return / inbound / VAS document released from this work order must pass the gate."""
    tenant = db.get(Tenant, user.tenant_id)
    system = db.get(ExternalSystem, wo.external_system_id) if wo.external_system_id else None
    refs = [*_hr_refs(tenant, system.code if system else "", wo.external_doc_no), _hr_job_ref(db, tenant, kind, obj)]
    return require_gate(db, user, user.employee_no, wo.work_package_code, wo.task_type, operation_code=wo.operation_code,
                        context=context, ref_no=ref_no, ref_type=kind, ref_id=obj.id, refs=refs, work_order_id=wo.id,
                        client_code=client_code)


def gate_task(db: Session, user: User, task: WorkTask, target_status: str) -> Optional[dict]:
    """/api/v1/tasks/{id}/transition → accepted / in_progress / completed. The person doing the work: the worker account,
    or for an admin the task's assignee (an admin moving an unassigned task is a supervisor action and not gated; main
    gates a completion only for the worker, who may finish a task an admin started unassigned)."""
    scope = task_scope(task)
    if not scope["work_package_code"]:
        return None
    subject = user.employee_no if user.role == "worker" else task.assigned_employee_no
    if not subject:
        return None
    return _gate_task_as(db, user, task, subject, TASK_CONTEXTS.get(target_status, "task_start"))


def _documents_for_ref(db: Session, tenant_id: str, ref: str) -> list[tuple[str, Any, Any]]:
    """(kind, object, column of WorkOrder) of the return / inbound / VAS documents and the WorkTasks a scanned doc_ref
    names: RMA or tracking no, ASN no, VAS no, or the owner's document number of a released work order."""
    codes = list({ref, ref.upper()})
    out: list[tuple[str, Any, Any]] = []
    out += [("return", r, WorkOrder.return_order_id) for r in db.scalars(select(ReturnOrder).where(
        ReturnOrder.tenant_id == tenant_id, ReturnOrder.rma_no.in_(codes) | ReturnOrder.tracking_no.in_(codes))).all()]
    out += [("inbound", r, WorkOrder.inbound_order_id) for r in db.scalars(select(InboundOrder).where(
        InboundOrder.tenant_id == tenant_id, InboundOrder.asn_no.in_(codes))).all()]
    out += [("vas", r, WorkOrder.vas_order_id) for r in db.scalars(select(VasOrder).where(
        VasOrder.tenant_id == tenant_id, VasOrder.vas_no.in_(codes))).all()]
    for wo in db.scalars(select(WorkOrder).where(WorkOrder.tenant_id == tenant_id, WorkOrder.external_doc_no.in_(codes),
                                                 WorkOrder.work_task_id.is_not(None)).order_by(WorkOrder.received_at.desc())).all():
        task = db.get(WorkTask, wo.work_task_id)
        if task is not None:
            out.append(("task", task, None))
    return out


# /api/v1/scans actions that record the yard (dock door, vehicle), not work on a document: their doc_ref is a container
# or vehicle number, which may equal an owner's document number, an ASN number or the work ref of a work-package task
# (a headhaul task's ref is often its container number). Every other scan action (receipt, putaway, count, count_adjust,
# pick, pack, ship, return, transfer, exception, and any added later) is work.
SCAN_YARD_ACTIONS = frozenset({"dock_in", "dock_out", "vehicle_checkin", "vehicle_dispatch"})


def gate_scan(db: Session, user: User, doc_ref: str, action: str) -> Optional[dict]:
    """/api/v1/scans of work (not yard events) whose doc_ref is a WorkTask of a work package, or a document released
    from a work order of a work package (RMA / tracking no, ASN no, VAS no, the owner's document no): the scanning
    worker must pass the gate."""
    ref = (doc_ref or "").strip()
    if user.role != "worker" or not ref or action in SCAN_YARD_ACTIONS:
        return None
    task = db.scalar(select(WorkTask).where(WorkTask.tenant_id == user.tenant_id, WorkTask.external_ref == ref))
    if task is not None and task_scope(task)["work_package_code"]:
        return _gate_task_as(db, user, task, user.employee_no, "scan")
    for kind, obj, column in _documents_for_ref(db, user.tenant_id, ref):
        if kind == "task":
            if task_scope(obj)["work_package_code"]:
                return _gate_task_as(db, user, obj, user.employee_no, "scan")
            continue
        wo = _order_for(db, user.tenant_id, column, obj.id)
        if wo is not None:
            number = {"return": "rma_no", "inbound": "asn_no", "vas": "vas_no"}[kind]
            return _gate_order(db, user, wo, kind, obj, context="scan", ref_no=getattr(obj, number),
                               client_code=obj.client_code or "")
    return None


def gate_return(db: Session, user: User, row: ReturnOrder, action: str) -> Optional[dict]:
    """Return receive / inspect / complete of a return order released from a work order of a work package (ext/returns.py)."""
    if user.role != "worker":
        return None
    wo = _order_for(db, user.tenant_id, WorkOrder.return_order_id, row.id)
    if wo is None:
        return None
    return _gate_order(db, user, wo, "return", row, context=f"return_{action}", ref_no=row.rma_no, client_code=row.client_code or "")


def gate_vas(db: Session, user: User, row: VasOrder, action: str) -> Optional[dict]:
    """VAS start / complete of a VAS order released from a work order of a work package (ext/vas.py). A VAS order made in
    the console carries no work package (VasOrder has no such field) and is not gated."""
    if user.role != "worker":
        return None
    wo = _order_for(db, user.tenant_id, WorkOrder.vas_order_id, row.id)
    if wo is None:
        return None
    return _gate_order(db, user, wo, "vas", row, context=f"vas_{action}", ref_no=row.vas_no, client_code=row.client_code or "")


def gate_inbound(db: Session, user: User, row: Optional[InboundOrder], action: str) -> Optional[dict]:
    """Inbound arrive / receive / finish / putaway of an inbound order released from a work order of a work package
    (ext/inbound.py; receive-carton books through receive). Console ASNs are not gated."""
    if user.role != "worker" or row is None:
        return None
    wo = _order_for(db, user.tenant_id, WorkOrder.inbound_order_id, row.id)
    if wo is None:
        return None
    return _gate_order(db, user, wo, "inbound", row, context=f"inbound_{action}", ref_no=row.asn_no, client_code=row.client_code or "")


def snapshot_package_model(db: Session, tenant: Any, code: Optional[str]) -> Optional[str]:
    """HR's delivery model (werkvertrag / dienstvertrag / aueg) of this work package in the snapshot this warehouse holds,
    or None when there is no snapshot or HR does not list the package. tenant: a Tenant or its id. Package numbers are
    compared without case ('wp-w', a code saved before codes were upper-cased, is HR's WP-W). HR is the master of a
    package's model; a local mapping that says otherwise is wrong (mapping_model_conflict)."""
    wp = (code or "").strip().upper()
    tenant_id = tenant if isinstance(tenant, str) else getattr(tenant, "id", None)
    if not wp or not tenant_id:
        return None
    snap = snapshot_payload(current_snapshot(db, tenant_id))
    package = next((p for p in snap.get("work_packages") or []
                    if isinstance(p, dict) and str(p.get("package_no") or "").strip().upper() == wp), None)
    return (package.get("delivery_model") or None) if package else None


def mapping_model_conflict(db: Session, tenant: Any, code: Optional[str], delivery_model: Optional[str]) -> Optional[str]:
    """Why a local mapping may not be saved with this delivery model (Chinese, for a 409), or None: HR's snapshot lists the
    package with another model. No snapshot entry for the package → no conflict (the local model is used)."""
    hr_model = snapshot_package_model(db, tenant, code)
    model = (delivery_model or "").strip().lower()
    if not hr_model or not model or hr_model == model:
        return None
    return (f"工作包 {code} 在 HR 里是{DELIVERY_SHORT.get(hr_model, hr_model)}（{hr_model}），这条映射写的是"
            f"{DELIVERY_SHORT.get(model, model)}（{model}）：合同模式以 HR 为准。请把合同模式改成和 HR 一致；"
            "如果 HR 写错了，请先在 HR 里改工作包，等下一次同步后再保存")


def gate_requested_assignee(db: Session, user: User, wo: WorkOrder) -> str:
    """Release of a work order as a WorkTask: the worker the owner named is kept only on aueg packages — HR's model of the
    package (snapshot) decides; the local mapping's model only when the snapshot has no entry for the package — and is
    assigned only when the gate clears them; otherwise the name is dropped and logged and the task stays unassigned.
    Returns the assignee."""
    emp = (wo.requested_employee_no or "").strip()
    if not emp:
        return ""
    tenant = db.get(Tenant, wo.tenant_id)
    ref = f"{wo.external_doc_no}@{wo.external_version}"
    hr_model = snapshot_package_model(db, tenant, wo.work_package_code)
    model = hr_model or wo.delivery_model or ""
    if model != "aueg":
        from ext.workorders import log_assignee_ignored
        source = "放行"
        if hr_model and hr_model != wo.delivery_model:
            source = (f"放行时按 HR 快照核对：工作包 {wo.work_package_code} 在 HR 里是{DELIVERY_SHORT.get(hr_model, hr_model)}，"
                      f"本地映射写的是{DELIVERY_SHORT.get(wo.delivery_model, wo.delivery_model or '未映射')}（请改正本地映射）")
        log_assignee_ignored(db, wo.tenant_id, ref, emp, model, actor_id=user.id, work_order_id=wo.id, source=source)
        wo.requested_employee_no = ""
        return ""
    result = gate(db, tenant, emp, wo.work_package_code, wo.task_type, operation_code=wo.operation_code)
    if result["allowed"]:
        return emp
    result = {**result, "message": f"仓库方指定的工号 {emp} 未通过资质门禁，任务保持未指派，由调度员派人。{result['message']}"}
    log_refusal(db, wo.tenant_id, result, context="assign", ref_no=ref, ref_type="work_order",
                ref_id=wo.id, actor_id=user.id, work_order_id=wo.id, client_code=wo.owner_code or "")
    wo.requested_employee_no = ""
    return ""


# ── console API ──────────────────────────────────────────────────────────────

def _summary(snap: Optional[HrSnapshot]) -> dict:
    try:
        return json.loads(snap.summary_json or "{}") if snap else {}
    except ValueError:
        return {}


@router.get("/hr-sync")
def status(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """下发通道 status: paired?, snapshot version and age, staleness setting, last pull, open refusals today."""
    tenant = db.get(Tenant, user.tenant_id)
    st = snapshot_status(db, tenant)
    snap = current_snapshot(db, tenant.id)
    since = datetime.combine(local_day(), datetime.min.time(), WAREHOUSE_TZ)
    refused = db.scalar(select(func.count(WmsException.id)).where(WmsException.tenant_id == tenant.id,
                        WmsException.category == "qualification_refused", WmsException.status == "open",
                        WmsException.created_at >= since)) or 0
    return {**st, "summary": _summary(snap), "refused_today": int(refused), "downlink_url": downlink_url(tenant) if user.role == "admin" else "",
            "reasons": REASONS}


class SettingsIn(BaseModel):
    max_age_hours: int = Field(ge=MAX_AGE_RANGE[0], le=MAX_AGE_RANGE[1])


@router.put("/hr-sync/settings")
def save_settings(body: SettingsIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """快照最长有效小时数 (1–72, default 6): older than this → qualification-gated work stops."""
    tenant = db.get(Tenant, user.tenant_id)
    state = sync_state(db, tenant.id)
    state.max_age_hours, state.updated_by = body.max_age_hours, user.id
    db.flush()
    if snapshot_status(db, tenant)["gate_active"]:
        check_stale(db, tenant)
    db.commit()
    return snapshot_status(db, tenant)


@router.post("/hr-sync/pull")
def pull_now(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """立即同步: pull HR's snapshot now (also runs every integration round)."""
    tenant = db.get(Tenant, user.tenant_id)
    if not paired(tenant):
        raise HTTPException(409, "还没有对接 HR：先在「系统设置 → 对接 HR 系统」粘贴 HR 生成的对接码")
    try:
        result = pull_snapshot(db, tenant, force=True)
        check_stale(db, tenant)
        db.commit()
    except OperationalError as exc:  # a new snapshot remaps open orders while an accept holds them: 409, never 500
        from ext.workorders import _deadlock_409
        _deadlock_409(db, exc)
    return {"result": result, "status": snapshot_status(db, tenant)}


@router.get("/hr-sync/snapshot")
def snapshot_view(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """The current snapshot as stored here (work packages, HR mappings, emp_no → qualifications, dispatch lists)."""
    snap = current_snapshot(db, user.tenant_id)
    if snap is None:
        raise HTTPException(404, "还没有收到 HR 的快照")
    data = snapshot_payload(snap)
    return {"version": snap.version, "fetched_at": _iso(snap.fetched_at), "confirmed_at": _iso(snap.confirmed_at), "summary": _summary(snap),
            **{k: data.get(k) for k in ("day", "warehouse_code", "work_packages", "mappings", "qualifications", "dispatch", "skill_names")},
            "sop_revisions": data.get("sop_revisions") or []}


def _revision_in(data: dict, rev_id: str) -> Optional[dict]:
    raw = data.get("sop_revisions") if isinstance(data, dict) else None
    hit = next((r for r in raw if isinstance(r, dict) and str(r.get("id")) == str(rev_id)), None) if isinstance(raw, list) else None
    return clean_sop_revision(hit) if hit is not None else None


def find_sop_revision(db: Session, tenant_id: str, rev_id: str) -> tuple[Optional[dict], Optional[HrSnapshot], bool]:
    """(entry, snapshot it came from, from the current snapshot?) of one SOP revision. The revision frozen on a work
    order may already be replaced in HR: then the newest of the kept older snapshots (KEEP_SNAPSHOTS) that still holds
    it gives its steps."""
    current = current_snapshot(db, tenant_id)
    hit = _revision_in(snapshot_payload(current), rev_id) if current is not None else None
    if hit is not None:
        return hit, current, True
    for snap in db.scalars(select(HrSnapshot).where(HrSnapshot.tenant_id == tenant_id).order_by(HrSnapshot.confirmed_at.desc())).all():
        if current is not None and snap.id == current.id:
            continue
        try:
            data = json.loads(snap.payload_json or "{}")
        except ValueError:
            continue
        hit = _revision_in(data, rev_id)
        if hit is not None:
            return hit, snap, False
    return None, current, False


def _revision_brief(r: dict) -> dict:
    return {k: r.get(k) for k in ("id", "sop_code", "revision_no", "version_label", "title", "sha256", "change_class")} | {
        "step_count": len(r.get("steps") or []), "check_count": sum(len(s.get("checks") or []) for s in r.get("steps") or [])}


@router.get("/hr-sync/sop-revisions")
def sop_revisions_list(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """The SOP revisions HR sent with the current snapshot (contract C2), without the step texts. Reading is not work:
    a stale snapshot does not block it, the answer says so."""
    tenant = db.get(Tenant, user.tenant_id)
    st = snapshot_status(db, tenant)
    data = snapshot_payload(current_snapshot(db, tenant.id))
    revisions = [x for x in (clean_sop_revision(r) for r in data.get("sop_revisions") or [] if isinstance(r, dict)) if x is not None] \
        if isinstance(data.get("sop_revisions"), list) else []
    return {"snapshot_version": st["version"], "stale": st["stale"], "sent_by_hr": "sop_revisions" in data,
            "revisions": [_revision_brief(r) for r in revisions]}


@router.get("/hr-sync/sop-revisions/{rev_id}")
def sop_revision_view(rev_id: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """The steps (title, how, checks, evidence) of one SOP revision, by HR's revision id (the id frozen on work orders,
    tasks and return units): from the current snapshot, else from an older kept snapshot. `newer` names the revision HR
    publishes now for the same SOP when it is a different one. Staff only (admin / worker): SOPs are our working
    instructions, the client portal does not show them."""
    tenant = db.get(Tenant, user.tenant_id)
    st = snapshot_status(db, tenant)
    hit, snap, current = find_sop_revision(db, tenant.id, rev_id.strip())
    if hit is None:
        raise HTTPException(404, f"HR 下发的快照里没有这个 SOP 修订（编号 {rev_id[:64]}）：HR 还没下发它的步骤，"
                                 "或者它已经被新版本替换很久了。请看纸面 SOP 或问组长")
    data = snapshot_payload(current_snapshot(db, tenant.id))
    newest = next((r for r in (data.get("sop_revisions") or []) if isinstance(r, dict) and r.get("sop_code") == hit["sop_code"]
                   and str(r.get("id")) != str(hit["id"])), None) if isinstance(data.get("sop_revisions"), list) else None
    notes = []
    if newest is not None:
        notes.append(f"HR 现在发布的是 {hit['sop_code']} 第 {newest.get('revision_no')} 版；这里是工单上冻结的第 {hit['revision_no']} 版，按冻结的版本做")
    elif not current:
        notes.append("这个版本只在较早的 HR 快照里，HR 现在的快照里已经没有这个 SOP")
    if st["stale"]:
        notes.append("HR 快照已过期：步骤是最后一次收到的内容")
    return {"revision": hit, "from_current_snapshot": current, "snapshot_version": snap.version if snap is not None else None,
            "newer": {"id": newest.get("id"), "revision_no": newest.get("revision_no"), "version_label": newest.get("version_label")}
            if newest is not None else None, "stale": st["stale"], "note": "；".join(notes)}


class CheckIn(BaseModel):
    employee_no: str = Field(default="", max_length=80)
    work_package_code: str = Field(min_length=1, max_length=80)
    task_type: str = Field(default="", max_length=30)
    operation_code: Optional[str] = Field(default=None, max_length=60)


@router.post("/hr-sync/check")
def check(body: CheckIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """开工前自查 (dry run, not logged): would this employee pass the gate? A worker can only check themselves."""
    emp = user.employee_no if user.role == "worker" else body.employee_no
    return gate(db, db.get(Tenant, user.tenant_id), emp, body.work_package_code, body.task_type, operation_code=body.operation_code)
