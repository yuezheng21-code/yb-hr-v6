"""进场规则：谁在哪一天能进哪个现场（实施总计划 0.6 第 3–5 步，K1、K3；B§3.5，H34）。

``sites_on(人, 日)`` 是唯一的进场函数：打卡（routers/clock）、资质快照（services/qualification）、WMS 人员名单（跟着快照）、
单点登录（services/wms_sso）和没挂工作包的任务（routers/work_jobs 经 clock.employee_site_codes）都调它。

· 开关「只凭驻场进场」（SystemSetting ``site_access_placement_only``）关着（默认）：和以前完全一样 = 家仓 + 副仓 + 当天
  计划中或进行中的驻场所在的仓。
· 开关打开、而且日期不早于开关的生效日：当天计划中或进行中的驻场所在的仓 + 副仓，但有派遣包（进行中或暂停的 aueg
  工作包覆盖这一天）的现场，副仓不放行；家仓一律不放行（家仓只是组织属性：谁管他、成本中心、排班的默认现场）。
  其他现场的副仓暂时照旧放行，7.12 迁进绑定工作包、有日期的 ``site_grants``。
· 开关之前的日期按旧规则：``sites_on`` 照旧，接入和重新匹配用 ``match_sites``（旧规则另加那天合同上的仓，调仓之前的
  记录仍然认得出；接到 operations 的重新匹配是 2.6 的事）。

开关只能在「只靠家仓 / 副仓进场」清单（``access_report``）没有会被开关挡住的行时打开，不能强行打开（B2-P11）。生效日起，
每小时的任务重新跑清单，开关之后新出现的挡住行发红色提醒给 HR（``alert_new_blocking_rows``）。生效日之前，同一个任务按
生效日那天的清单提前提醒 HR：哪些行生效日起会被挡住，每行一次（F-P8，``prewarn_blocking_rows``）。
只读核对清单「同一天两个甲方」（``two_clients_report``，F-P6）：同一天同一个仓给两个及以上甲方干活的人。
这个设置不在 settings_store.DEFAULTS 里：系统设置的通用保存改不了它，只有 ``set_placement_only`` 能改。

打卡从不因为现场被拒（A 规则 4，K3）：当天有用工关系（``employed_on``）的人在任何启用的仓打卡都记下来；不在
``sites_on`` 里的标 ``unassigned_site``，进「待归属」队列（routers/clock）。"""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Iterable, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.models.employee import Employee

PLACEMENT_ONLY_KEY = "site_access_placement_only"   # SystemSetting (JSON dict); not in settings_store.DEFAULTS
LIVE_PLACEMENT_STATES = ("planned", "active")
AUEG_PACKAGE_STATES = ("active", "paused")
SWITCH_CONFIRMATIONS = {
    "placements_added": "清单里的人都已补了驻场，派遣现场先发了点名书",
    "lawyer_cases_handed_over": "已经在派遣现场没有驻场干过活的人，已交律师（5.1 R1）",
}
VIA_LABELS = {"home": "家仓", "secondary": "副仓"}


def _today() -> date:
    from backend.services.access import business_date
    return business_date()


# ── the parts ────────────────────────────────────────────────────────────────────────────────────────────────────────

def home_code(employee) -> Optional[str]:
    code = (getattr(employee, "primary_warehouse", None) or "").strip().upper()
    return code or None


def secondary_codes(employee) -> set[str]:
    """The secondary warehouses (a JSON array, or an old comma list) of an employee record."""
    raw = getattr(employee, "secondary_warehouses", None)
    if not raw:
        return set()
    try:
        secondary = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        secondary = str(raw).split(",")
    if not isinstance(secondary, list):
        return set()
    return {str(code).strip().upper() for code in secondary if isinstance(code, (str, int)) and str(code).strip()}


def assigned_codes(employee) -> set[str]:
    """Home + secondary warehouses (the old rule's own part, without placements)."""
    home = home_code(employee)
    return ({home} if home else set()) | secondary_codes(employee)


def placements_on(db: Session, employee_id: int, day: date) -> list:
    """Placements (WorkAssignment) planned or active on ``day`` — the rule clocking always used."""
    from backend.models.domain import WorkAssignment
    return db.scalars(select(WorkAssignment).where(
        WorkAssignment.employee_id == employee_id,
        WorkAssignment.status.in_(LIVE_PLACEMENT_STATES),
        WorkAssignment.effective_from <= day,
        or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= day),
    )).all()


def placement_codes(db: Session, employee_id: int, day: date) -> set[str]:
    return {(a.warehouse_code or "").strip().upper() for a in placements_on(db, employee_id, day) if a.warehouse_code}


def aueg_sites(db: Session, day: date) -> dict[str, list[str]]:
    """{warehouse code: [package_no…]} of the AÜG packages (active / paused) covering ``day``."""
    from backend.models.domain import WorkPackage
    out: dict[str, list[str]] = {}
    for code, no in db.execute(select(WorkPackage.warehouse_code, WorkPackage.package_no).where(
            WorkPackage.delivery_model == "aueg", WorkPackage.status.in_(AUEG_PACKAGE_STATES),
            WorkPackage.effective_from <= day,
            or_(WorkPackage.effective_until.is_(None), WorkPackage.effective_until >= day))
            .order_by(WorkPackage.package_no)).all():
        out.setdefault((code or "").strip().upper(), []).append(no)
    return out


def employed_on(employee, day: date) -> bool:
    """当天有用工关系：an active employee record whose employment covers ``day`` (join date on or before it, no leave
    date before it). Supplier staff count too (they are recorded and raise their own alert, 0.17 (a))."""
    if employee is None or (getattr(employee, "status", None) or "") != "active":
        return False
    join, leave = getattr(employee, "join_date", None), getattr(employee, "leave_date", None)
    return (join is None or join <= day) and (leave is None or leave >= day)


# ── the switch 「只凭驻场进场」 (step 5) ───────────────────────────────────────────────────────────────────────────────

def switch_state(db: Session) -> dict:
    """The stored switch: {enabled, effective_from, ...}; nothing stored → off."""
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, PLACEMENT_ONLY_KEY)
    if row is None or not row.value:
        return {"enabled": False}
    try:
        value = json.loads(row.value)
    except (TypeError, ValueError):
        return {"enabled": False}
    if not isinstance(value, dict) or value.get("enabled") is not True:
        return {**(value if isinstance(value, dict) else {}), "enabled": False}
    try:
        value["effective_from"] = date.fromisoformat(str(value.get("effective_from")))
    except ValueError:
        return {**value, "enabled": False}   # a stored switch without a valid date is not on
    return value


def placement_only_on(db: Session, day: date) -> bool:
    """Does the new rule (home warehouse does not grant) apply to ``day``? Only with the switch on and ``day`` not before
    its effective date: records dated before the switch keep the old rule."""
    state = switch_state(db)
    return state.get("enabled") is True and day >= state["effective_from"]


# ── the entry rule ───────────────────────────────────────────────────────────────────────────────────────────────────

def sites_on(db: Session, employee, day: Optional[date] = None) -> set[str]:
    """Where this person may work on ``day`` (default: today in Berlin). Switch off (or a day before it): home +
    secondary warehouses + planned / active placements that day, exactly as before. Switch on: placements + secondary
    warehouses at sites without an AÜG package that day; never the home warehouse."""
    if employee is None:
        return set()
    day = day or _today()
    placed = placement_codes(db, employee.id, day)
    if not placement_only_on(db, day):
        return assigned_codes(employee) | placed
    secondary = secondary_codes(employee) - set(aueg_sites(db, day))
    return placed | secondary


def contract_site_on(db: Session, employee_id: int, day: date) -> Optional[str]:
    """The warehouse named by the contract in force on ``day`` (the home site of that day, B§2.8: Employee.primary_warehouse
    only holds today's)."""
    from backend.services.contract_coverage import contract_on, coverage
    contract = contract_on(coverage(db, employee_id, day, day), day)
    code = (getattr(contract, "warehouse_code", None) or "").strip().upper() if contract is not None else ""
    return code or None


def match_sites(db: Session, employee, day: date) -> set[str]:
    """For ingest / re-match of a record of ``day`` (2.6 wires operations to it): before the switch the old rule —
    home + secondary + placements, plus the warehouse of that day's contract, so a record from before a transfer still
    matches — from the switch on ``sites_on``."""
    if employee is None:
        return set()
    if placement_only_on(db, day):
        return sites_on(db, employee, day)
    codes = assigned_codes(employee) | placement_codes(db, employee.id, day)
    contract_site = contract_site_on(db, employee.id, day)
    return codes | ({contract_site} if contract_site else set())


# ── step 4: who enters a site only through the home / secondary warehouse ─────────────────────────────────────────────

def access_report(db: Session, day: Optional[date] = None, employee_ids: Optional[Iterable[int]] = None) -> dict:
    """Read-only list of people who may enter an enabled site today only through their home or secondary warehouse,
    without a placement there. Per row: the site, via home / secondary, whether the site has an AÜG package that day,
    the days this person clocked in there without a placement (an AÜG site → 交律师), and whether the switch would stop
    their access (blocks_switch: the home warehouse anywhere, a secondary warehouse at an AÜG site). The switch can be
    switched on only while no row blocks it."""
    from backend.models.clock import ClockEvent
    from backend.models.domain import WorkAssignment
    from backend.models.warehouse import Warehouse
    day = day or _today()
    enabled = {(c or "").strip().upper(): n for c, n in db.execute(
        select(Warehouse.code, Warehouse.name).where(Warehouse.status == "active")).all()}
    aueg = aueg_sites(db, day)
    stmt = select(Employee).where(Employee.status == "active", or_(Employee.leave_date.is_(None), Employee.leave_date >= day))
    if employee_ids is not None:
        stmt = stmt.where(Employee.id.in_(list(employee_ids) or [-1]))
    people = db.scalars(stmt.order_by(Employee.emp_no, Employee.id)).all()
    ids = [e.id for e in people]
    placed: dict[int, set[str]] = {}
    upcoming: dict[tuple[int, str], date] = {}
    worked: dict[tuple[int, str], tuple[int, Optional[date]]] = {}
    if ids:
        for emp_id, code, start, until in db.execute(select(
                WorkAssignment.employee_id, WorkAssignment.warehouse_code, WorkAssignment.effective_from,
                WorkAssignment.effective_until).where(WorkAssignment.employee_id.in_(ids),
                                                      WorkAssignment.status.in_(LIVE_PLACEMENT_STATES))).all():
            code = (code or "").strip().upper()
            if start <= day and (until is None or until >= day):
                placed.setdefault(emp_id, set()).add(code)
            elif start > day and ((emp_id, code) not in upcoming or start < upcoming[(emp_id, code)]):
                upcoming[(emp_id, code)] = start
        for emp_id, code, n, last in db.execute(select(
                ClockEvent.employee_id, func.upper(ClockEvent.warehouse_code), func.count(func.distinct(ClockEvent.work_date)),
                func.max(ClockEvent.work_date)).where(ClockEvent.voided_at.is_(None),
                ClockEvent.employee_id.in_(ids), ClockEvent.clock_type == "in", ClockEvent.work_assignment_id.is_(None))
                .group_by(ClockEvent.employee_id, func.upper(ClockEvent.warehouse_code))).all():
            worked[(emp_id, code)] = (int(n or 0), last)
    rows = []
    for e in people:
        home, secondary = home_code(e), secondary_codes(e)
        candidates = ({home} if home else set()) | secondary
        for code in sorted(candidates - placed.get(e.id, set())):
            if code not in enabled:
                continue
            via = [v for v, hit in (("home", code == home), ("secondary", code in secondary)) if hit]
            has_aueg = code in aueg
            blocks = "home" in via or has_aueg
            days, last = worked.get((e.id, code), (0, None))
            nxt = upcoming.get((e.id, code))
            if has_aueg:
                action = "派遣现场：先发点名书，再补派遣驻场"
                if days:
                    action += "；已经在这里没有驻场干过活，交律师（5.1 R1）"
            elif blocks:
                action = "补驻场（挂到对的工作包上）"
            else:
                action = "开关打开后副仓照旧放行（7.12 迁进 site_grants）；最好也补驻场"
            rows.append({"employee_id": e.id, "emp_no": e.emp_no, "name": e.name, "warehouse_code": code,
                         "warehouse_name": enabled.get(code) or code, "via": via,
                         "via_label": " + ".join(VIA_LABELS[v] for v in via),
                         "site_has_aueg": has_aueg, "aueg_packages": aueg.get(code, []),
                         "worked_without_placement_days": days,
                         "last_worked_without_placement": last.isoformat() if last else None,
                         "lawyer": bool(has_aueg and days), "blocks_switch": blocks,
                         "next_placement_from": nxt.isoformat() if nxt else None, "action": action})
    blocking = sum(1 for r in rows if r["blocks_switch"])
    return {"day": day.isoformat(), "rows": rows, "total": len(rows), "blocking": blocking,
            "aueg_sites": sorted(aueg), "lawyer": sum(1 for r in rows if r["lawyer"]),
            "empty": blocking == 0}


def switch_view(db: Session) -> dict:
    """For the UI: the switch, who switched it and when, the confirmations, an override, the report's blocking count."""
    from backend.models.system_setting import SystemSetting
    state = switch_state(db)
    row = db.get(SystemSetting, PLACEMENT_ONLY_KEY)
    report = access_report(db)
    eff = state.get("effective_from")
    return {"enabled": state.get("enabled") is True, "default": False,
            "effective_from": eff.isoformat() if isinstance(eff, date) else (eff or None),
            "changed_by": row.updated_by if row is not None else None,
            "changed_at": row.updated_at.isoformat() + "Z" if row is not None and row.updated_at else None,
            "confirmed_by": state.get("confirmed_by"), "confirmed_at": state.get("confirmed_at"),
            "confirmations": {k: (state.get("confirmations") or {}).get(k) is True for k in SWITCH_CONFIRMATIONS},
            "required_confirmations": [{"code": k, "label": v} for k, v in SWITCH_CONFIRMATIONS.items()],
            "override": state.get("override"), "report_blocking": report["blocking"], "report_total": report["total"],
            "note": ("已打开：家仓不再放行；有派遣包的现场副仓也不放行。生效日之前的记录按旧规则。打卡照常记录，"
                     "不在驻场里的打卡标「待归属」。" if state.get("enabled") is True else
                     "没打开：家仓、副仓和驻场都放行（和以前一样）。清单清空后再打开。")}


class SwitchRefused(Exception):
    def __init__(self, status: int, detail):
        super().__init__(str(detail))
        self.status, self.detail = status, detail


def set_placement_only(db: Session, user, enabled: bool, *, confirmations: Optional[dict] = None,
                       override_reason: Optional[str] = None, effective_from: Optional[date] = None) -> dict:
    """Switch 「只凭驻场进场」 on or off (admin; the router checks the role). On needs both confirmations, an effective
    date not in the past (default today) and a report without blocking rows for that date. B2-P11: there is no override
    any more — a switch that changes who may work stays off until the list is cleared; ``override_reason`` is only
    accepted for older clients and never switches anything on. From the effective date the hourly job
    (``alert_new_blocking_rows``) re-runs the report and alerts HR about blocking rows that appeared after the switch.
    Off needs nothing. Raises SwitchRefused (nothing changed). Commits."""
    from backend.models.audit_log import AuditLog
    from backend.models.system_setting import SystemSetting
    who = getattr(user, "display_name", None) or user.username
    old = switch_state(db)
    now = datetime.utcnow().replace(microsecond=0)
    today = _today()
    if enabled:
        given = confirmations or {}
        missing = [label for code, label in SWITCH_CONFIRMATIONS.items() if given.get(code) is not True]
        if missing:
            raise SwitchRefused(422, "打开「只凭驻场进场」之前请先确认：" + "；".join(missing) + "。确认之前什么都没改")
        eff = effective_from or today
        if eff < today:
            raise SwitchRefused(422, "生效日不能早于今天：之前的记录按旧规则，不能倒着改")
        report = access_report(db, eff)
        if report["blocking"]:
            rows = [f"{r['emp_no']}@{r['warehouse_code']}" for r in report["rows"] if r["blocks_switch"]]
            raise SwitchRefused(409, {"code": "report_not_empty", "blocking": report["blocking"], "rows": rows[:200],
                                      "message": f"清单里还有 {report['blocking']} 行会被开关挡住（只靠家仓进场，或派遣现场只靠副仓）："
                                                 f"先补驻场（派遣现场先发点名书），清单清空后才能打开（{eff:%d.%m.%Y} 那天的清单）。"
                                                 "不能强行打开。什么都没改"})
        value = {"enabled": True, "effective_from": eff.isoformat(), "confirmed_by": who, "confirmed_at": now.isoformat() + "Z",
                 "confirmations": {k: True for k in SWITCH_CONFIRMATIONS}, "override": None}
        detail = (f"只凭驻场进场：{'开 → 开（改生效日）' if old.get('enabled') else '关 → 开'}，生效日 {eff.isoformat()}；已确认："
                  + "；".join(SWITCH_CONFIRMATIONS.values()) + "；清单清空")
    else:
        value = {"enabled": False, "switched_off_by": who, "switched_off_at": now.isoformat() + "Z",
                 "last_effective_from": (old["effective_from"].isoformat() if isinstance(old.get("effective_from"), date)
                                         else old.get("last_effective_from"))}
        detail = "只凭驻场进场：开 → 关（家仓、副仓又放行，和以前一样）" if old.get("enabled") else "只凭驻场进场：保持关"
    row = db.get(SystemSetting, PLACEMENT_ONLY_KEY)
    encoded = json.dumps(value, ensure_ascii=False)
    if row is None:
        db.add(SystemSetting(key=PLACEMENT_ONLY_KEY, value=encoded, updated_by=who, updated_at=now))
    else:
        row.value, row.updated_by, row.updated_at = encoded, who, now
    db.add(AuditLog(username=user.username, user_display=getattr(user, "display_name", None),
                    action="site_access_placement_only",
                    target_table="system_settings", target_id=PLACEMENT_ONLY_KEY, detail=detail[:2000]))
    db.commit()
    return switch_view(db)


# ── B2-P11: from the effective date on, the hourly job re-runs the report ────────────────────────────────────────────────
# The list is checked at switch time for the effective date only. People hired or moved afterwards (a home-only hire, a
# placement that ended) are stopped by the switch without anyone noticing. Each run from the effective date on compares the
# blocking rows of today's report with the rows already reported and sends HR one alert with the new ones. A row that
# disappears (placement added) is forgotten, so it is reported again if it comes back.
SWITCH_ALERTED_KEY = "site_access_placement_only_alerted"   # SystemSetting (JSON); not in settings_store.DEFAULTS
SWITCH_ALERT = "[红色提醒] 「只凭驻场进场」挡住了新的人"
# F-P8: switched on for a later effective date, the hourly job also looks ahead — the report for the effective date — and
# warns HR once per row that will be blocked from that date (a home-only hire between the switch and its effective date),
# so the placement can be added before 00:00 of the effective date stops the WMS snapshot, roster and single sign-on.
SWITCH_PREWARN = "[提醒] 「只凭驻场进场」生效日起会挡住的人"


def _alerted(db: Session):
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, SWITCH_ALERTED_KEY)
    try:
        stored = json.loads(row.value) if row is not None and row.value else {}
    except (TypeError, ValueError):
        stored = {}
    return row, stored if isinstance(stored, dict) else {}


def _store_alerted(db: Session, row, value: dict) -> None:
    from backend.models.system_setting import SystemSetting
    encoded = json.dumps(value, ensure_ascii=False)
    now = datetime.utcnow().replace(microsecond=0)
    if row is None:
        db.add(SystemSetting(key=SWITCH_ALERTED_KEY, value=encoded, updated_by="system", updated_at=now))
    else:
        row.value, row.updated_by, row.updated_at = encoded, "system", now


def _report_lines(rows: list[dict]) -> str:
    lines = [f"· {r['name']}（{r['emp_no']}）在 {r['warehouse_code']}：只靠{r['via_label']}进场" +
             ("，这个现场有派遣包" if r["site_has_aueg"] else "") + f"。{r['action']}" for r in rows[:50]]
    more = f"\n……另外还有 {len(rows) - 50} 行，见「进场与待归属」的清单" if len(rows) > 50 else ""
    return "\n".join(lines) + more


def prewarn_blocking_rows(db: Session, day: Optional[date] = None) -> int:
    """F-P8: with the switch on and ``day`` before its effective date, warn HR once per row of the report for the
    effective date that will be blocked from then on. A row that disappears (placement added) is forgotten and warned
    again if it comes back. Returns the number of rows warned now. Commits only when something changed."""
    from backend.models.message import SystemMessage
    day = day or _today()
    state = switch_state(db)
    if state.get("enabled") is not True or day >= state["effective_from"]:
        return 0
    eff = state["effective_from"]
    row, stored = _alerted(db)
    same = stored.get("effective_from") == eff.isoformat()
    known = set(stored.get("prewarned") or []) if same else set()
    report = access_report(db, eff)
    blocking = {f"{r['emp_no']}@{r['warehouse_code']}": r for r in report["rows"] if r["blocks_switch"]}
    new = [blocking[k] for k in sorted(set(blocking) - known)]
    keep = sorted(set(blocking))
    if new:
        db.add(SystemMessage(
            sender="system", sender_display="进场规则", recipient_role="hr", msg_type="alert", priority="high",
            subject=f"{SWITCH_PREWARN}：{eff:%Y-%m-%d} 起 {len(new)} 行"[:200],
            body=(f"「只凭驻场进场」从 {eff:%d.%m.%Y} 起生效。按 {eff:%d.%m.%Y} 那天的进场清单，下面 {len(new)} 行生效日起会被挡住"
                  "（只靠家仓进场，或派遣现场只靠副仓）：从那天 00:00 起他们不在 WMS 快照和人员名单里，单点登录也会被拒。"
                  "打卡照常记录（标「待归属」），工资照常。请在生效日之前在「驻场编制」给他们补驻场（派遣现场先发点名书）。\n"
                  + _report_lines(new))))
    if new or keep != sorted(known):
        _store_alerted(db, row, {"effective_from": eff.isoformat(), "rows": (stored.get("rows") or []) if same else [],
                                 "prewarned": keep, "checked_on": day.isoformat()})
        db.commit()
    return len(new)


def alert_new_blocking_rows(db: Session, day: Optional[date] = None) -> int:
    """Hourly (via routers/clock.escalate_missing_clock_out_tasks): with the switch on and ``day`` (default today) on or
    after its effective date, alert HR about blocking rows of the report that were not reported yet. Returns the number
    of new rows (0 = nothing sent). Commits only when something changed. Before the effective date it looks ahead instead
    (F-P8, prewarn_blocking_rows)."""
    from backend.models.message import SystemMessage
    from backend.models.system_setting import SystemSetting
    day = day or _today()
    if not placement_only_on(db, day):
        return prewarn_blocking_rows(db, day)
    state = switch_state(db)
    eff = state["effective_from"].isoformat()
    row = db.get(SystemSetting, SWITCH_ALERTED_KEY)
    try:
        stored = json.loads(row.value) if row is not None and row.value else {}
    except (TypeError, ValueError):
        stored = {}
    known = set(stored.get("rows") or []) if isinstance(stored, dict) and stored.get("effective_from") == eff else set()
    report = access_report(db, day)
    blocking = {f"{r['emp_no']}@{r['warehouse_code']}": r for r in report["rows"] if r["blocks_switch"]}
    new = [blocking[k] for k in sorted(set(blocking) - known)]
    keep = sorted(set(blocking))
    if new:
        lines = [f"· {r['name']}（{r['emp_no']}）在 {r['warehouse_code']}：只靠{r['via_label']}进场" +
                 ("，这个现场有派遣包" if r["site_has_aueg"] else "") + f"。{r['action']}" for r in new[:50]]
        more = f"\n……另外还有 {len(new) - 50} 行，见「进场与待归属」的清单" if len(new) > 50 else ""
        db.add(SystemMessage(
            sender="system", sender_display="进场规则", recipient_role="hr", msg_type="alert", priority="urgent",
            subject=f"{SWITCH_ALERT}：{day:%Y-%m-%d} {len(new)} 行"[:200],
            body=(f"「只凭驻场进场」从 {state['effective_from']:%d.%m.%Y} 起生效。{day:%d.%m.%Y} 的进场清单里有 {len(new)} 行是打开开关之后"
                  "新出现的：这些人现在只靠家仓（或派遣现场只靠副仓）进场，开关挡住了他们的 WMS 快照、人员名单、单点登录和没挂工作包"
                  "的任务。打卡照常记录（标「待归属」），工资照常。请尽快在「驻场编制」给他们补驻场（派遣现场先发点名书）；"
                  "派遣现场没有驻场干过活的交律师。\n" + "\n".join(lines) + more)))
    if new or keep != sorted(known):
        value = json.dumps({"effective_from": eff, "rows": keep, "checked_on": day.isoformat()}, ensure_ascii=False)
        now = datetime.utcnow().replace(microsecond=0)
        if row is None:
            db.add(SystemSetting(key=SWITCH_ALERTED_KEY, value=value, updated_by="system", updated_at=now))
        else:
            row.value, row.updated_by, row.updated_at = value, "system", now
        db.commit()
    return len(new)


# ── F-P6 (lead's decision on issue #128 topic 3): two clients at one site on one day — read-only review list ──────────────
# Since K2 one person may hold placements of different clients at one warehouse on the same day (e.g. Werk of client A and
# Dienst of client B, or an AÜG package next to a Werk package). Who gives the instructions (Weisungsrecht) is then easily
# mixed up: only an AÜG client may direct the person, a Werk / Dienst client may not. The daily list shows everyone who
# clocked at a warehouse that day and whose clock segments or placements there that day belong to two or more clients.
# Read-only, for HR, admin and the operations director (routers/clock GET /two-clients). Nothing is blocked or changed.
TWO_CLIENTS_MODEL_LABELS = {"aueg": "派遣", "werkvertrag": "承揽", "dienstvertrag": "服务"}


def two_clients_report(db: Session, day: Optional[date] = None) -> dict:
    from collections import defaultdict
    from backend.models.clock import ClockEvent
    from backend.models.domain import WorkAssignment, WorkPackage
    from backend.models.finance import Customer
    from backend.services.clock_drafts import _pair_events, _pair_package, _real, clock_shifts, day_timeline
    day = day or _today()
    shifts: dict[tuple[int, str], list] = defaultdict(list)
    day_events: dict[int, list] = defaultdict(list)
    for e in db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.work_date == day)
                        .order_by(ClockEvent.employee_id, ClockEvent.order_key)).all():
        shifts[(e.employee_id, (e.warehouse_code or "").strip().upper())].append(e)
        day_events[e.employee_id].append(e)
    # F-23: the minutes of a pair are those that really passed, measured on the person's whole day (all warehouses): on the
    # night of a clock change one warehouse's events alone know neither the day they lie on nor the change in front of them
    timeline = {emp: day_timeline(evs) for emp, evs in day_events.items()}
    shift = {emp: clock_shifts(evs) for emp, evs in day_events.items()}
    people = {k[0] for k in shifts}
    placed: dict[tuple[int, str], set[int]] = defaultdict(set)
    if people:
        for emp_id, code, pkg_id in db.execute(select(
                WorkAssignment.employee_id, WorkAssignment.warehouse_code, WorkAssignment.work_package_id).where(
                WorkAssignment.employee_id.in_(people), WorkAssignment.status.in_(LIVE_PLACEMENT_STATES + ("completed",)),
                WorkAssignment.effective_from <= day,
                or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= day))).all():
            placed[(emp_id, (code or "").strip().upper())].add(pkg_id)
    pkg_ids = {e.work_package_id for evs in shifts.values() for e in evs if e.work_package_id}
    pkg_ids |= {p for ids in placed.values() for p in ids}
    packages = {p.id: p for p in db.scalars(select(WorkPackage).where(WorkPackage.id.in_(pkg_ids or {-1}))).all()}
    names = dict(db.execute(select(Customer.id, Customer.name).where(
        Customer.id.in_({p.customer_id for p in packages.values()} or {-1}))).all())
    rows = []
    for (emp_id, code), evs in shifts.items():
        minutes: dict[int, int] = defaultdict(int)
        for pair in _pair_events(evs, timeline[emp_id]) or []:
            package = _pair_package(pair)
            if package:
                minutes[package] += _real(pair[0], pair[1], pair[2], pair[3], shift[emp_id])
        clocked = {e.work_package_id for e in evs if e.work_package_id}
        planned = placed.get((emp_id, code), set())
        clients: dict[int, dict] = {}
        for pkg_id in sorted(clocked | planned):
            pkg = packages.get(pkg_id)
            if pkg is None:
                continue
            c = clients.setdefault(pkg.customer_id, {"customer_id": pkg.customer_id, "customer": names.get(pkg.customer_id) or "—",
                                                     "packages": [], "clocked_hours": 0.0, "from": []})
            c["packages"].append({"work_package_id": pkg.id, "package_no": pkg.package_no, "delivery_model": pkg.delivery_model,
                                  "delivery_label": TWO_CLIENTS_MODEL_LABELS.get(pkg.delivery_model, pkg.delivery_model)})
            c["clocked_hours"] = round(c["clocked_hours"] + minutes.get(pkg_id, 0) / 60, 2)
            for label, hit in (("打卡分段", pkg_id in clocked), ("驻场", pkg_id in planned)):
                if hit and label not in c["from"]:
                    c["from"].append(label)
        if len(clients) < 2:
            continue
        emp = db.get(Employee, emp_id)
        has_aueg = any(p["delivery_model"] == "aueg" for c in clients.values() for p in c["packages"])
        rows.append({
            "employee_id": emp_id, "emp_no": emp.emp_no if emp else None, "name": emp.name if emp else evs[0].emp_name,
            "work_date": day.isoformat(), "warehouse_code": code, "clients": list(clients.values()),
            "has_aueg": has_aueg, "switches": sum(1 for e in evs if e.clock_type == "in" and e.clock_method == "switch"),
            "unassigned_open": sum(1 for e in evs if e.clock_type == "in" and e.unassigned_site and e.site_resolution is None),
            "check": ("有派遣包：只有派遣甲方可以指挥他，其他甲方（承揽 / 服务）不能指挥。请核对这一天是谁给他下的指令、"
                      "工时是不是按段分到各自的工作包" if has_aueg else
                      "承揽 / 服务的甲方都不能直接指挥我们的人：请核对这一天现场是谁下的指令（应当是我们的组长），"
                      "工时是不是按段分到各自的工作包")})
    rows.sort(key=lambda r: (r["warehouse_code"], r["emp_no"] or "", r["employee_id"]))
    return {"day": day.isoformat(), "rows": rows, "total": len(rows), "with_aueg": sum(1 for r in rows if r["has_aueg"]),
            "note": "只读核对清单（Weisungsrecht 风险）：同一天同一个仓给两个及以上甲方干活的人（按打卡分段和驻场算）。"
                    "不拦打卡，不改工时，不扣工资。"}


# ── for billing (interface): shifts still in the 待归属 queue ─────────────────────────────────────────────────────────────

def open_unassigned_shifts(db: Session, start: date, end: date) -> set[tuple[int, date, str]]:
    """(employee_id, work_date, warehouse code) of the shifts in [start, end] that are still 待归属 (recorded at a site that
    was not the person's, HR has not decided). Billing should leave the timesheets of these keys out of an invoice draft
    until HR assigned them (A§2.7 (6): pay goes on, billing waits for the assignment). A rejected shift belongs to no
    placement and should not be billed either: see rejected_unassigned_shifts."""
    from backend.models.clock import ClockEvent
    return {(emp, day, (code or "").strip().upper()) for emp, day, code in db.execute(select(
        ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.warehouse_code).where(ClockEvent.voided_at.is_(None),
        ClockEvent.unassigned_site.is_(True), ClockEvent.site_resolution.is_(None),
        ClockEvent.work_date >= start, ClockEvent.work_date <= end).distinct()).all()}


def rejected_unassigned_shifts(db: Session, start: date, end: date) -> set[tuple[int, date, str]]:
    """(employee_id, work_date, warehouse code) of the 待归属 shifts HR rejected (they belong to no placement)."""
    from backend.models.clock import ClockEvent
    return {(emp, day, (code or "").strip().upper()) for emp, day, code in db.execute(select(
        ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.warehouse_code).where(ClockEvent.voided_at.is_(None),
        ClockEvent.unassigned_site.is_(True), ClockEvent.site_resolution == "rejected",
        ClockEvent.work_date >= start, ClockEvent.work_date <= end).distinct()).all()}
