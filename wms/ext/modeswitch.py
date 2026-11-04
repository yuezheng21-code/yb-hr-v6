"""模式切换报告 (docs/实施总计划_打卡人员与WMS.md 0.10, docs/WMS定位_甲方任务前台.md 3.6). Read only.

When 0.10 goes live every warehouse whose own-stock behaviour stops (no fees, no seller functions — everything except a
warehouse in mode 'stock' with WMS_ALLOW_STOCK=1, which production never sets) switches at once, and the platform PUT's
switch check does not run for them. Before go-live the report is run on production (wms/scripts/mode_switch_report.py)
and every open item gets a decision; documents finish with the behaviour they were created with.

Covered warehouses (production rule: WMS_ALLOW_STOCK off):
  · explicit labour / hub;
  · empty mode resolved by the HR snapshot's wms_mode (paired, no mode in the snapshot yet → hub in production);
  · empty mode never paired — counted as 'hub' in production (the switch this plan adds to the WMS paper);
  · explicit stock — production does not open WMS_ALLOW_STOCK, it is turned into hub (A question 17).
Items per warehouse: open waves with reservations, mode-A returns (return orders / units), open handover manifests,
fees not on a statement (with their ids, to void one by one), active shop connections, webhook subscriptions, API keys,
carrier accounts with live labels that were not voided, client (seller) users. Nothing here writes; the caller never
commits (the script opens a read-only session).

The platform PUT (ext/platform.py) runs the same checklist on every later mode change of a warehouse and opens one
'mode_switch_open_items' exception when something is open (it does not block HR's sync)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

import main
from main import PickAllocation, PickWave, Tenant, User

CATEGORIES = {
    "explicit": "非 stock 租户（labour / hub）",
    "snapshot": "空模式：按 HR 快照",
    "paired_no_snapshot": "空模式：已对接 HR、快照里还没有模式（生产里按 hub）",
    "never_paired": "空模式：从没对接过 HR（生产里按 hub）",
    "stock": "stock 仓：生产不打开 WMS_ALLOW_STOCK，转成 hub（A 问题 17）",
}
ITEMS = {  # key → (label, what to decide)
    "open_waves": ("开着的波次（有库存预占）", "按建单时的行为走完（拣完、打包、交接），或取消波次释放预占"),
    "mode_a_returns": ("模式 A 退货（退货单 / 逐件）", "按建单时的行为走完；新的退货一律模式 B（工单任务）"),
    "open_manifests": ("没关的交接单", "装车交接后关单；关单时不再记费"),
    "unreconciled_fees": ("没进对账单的卖家费用（FeeEntry）", "管理员带原因作废（POST /api/v2/fees/{id}/void）；WMS 以后不再记费"),
    "platform_connections": ("活跃的平台连接（店铺）", "停用连接；订单改由仓库方推送 / 我方管理员导入"),
    "webhook_subscriptions": ("卖家 webhook 订阅", "停用；以后按外部系统订阅（阶段 3）"),
    "api_keys": ("卖家 API key", "吊销（卖家开放接口已停用）"),
    "carrier_accounts": ("有未作废真实面单的物流账号", "面单由仓库方出；已买的面单按原流程交接或在承运商处作废"),
    "client_users": ("卖家（client）账号", "已不能登录；确认后停用账号"),
}


def production_mode(db: Session, tenant: Tenant) -> tuple[str, str]:
    """(mode after go-live with WMS_ALLOW_STOCK off, category key)."""
    from ext import hrsync
    mode = (tenant.wms_mode or "").strip().lower()
    if mode == "stock":
        return "hub", "stock"
    if mode in main.WMS_MODES:
        return mode, "explicit"
    snap = hrsync.current_snapshot(db, tenant.id)
    resolved = str(hrsync.snapshot_payload(snap).get("wms_mode") or "").strip().lower()
    if resolved in main.WMS_MODES:
        return (resolved if resolved != "stock" else "hub"), "snapshot"
    if hrsync.paired(tenant) or snap is not None:
        return "hub", "paired_no_snapshot"
    return "hub", "never_paired"


def _count(db: Session, stmt) -> int:
    return int(db.scalar(stmt) or 0)


def tenant_items(db: Session, tenant_id: str) -> dict:
    """The checklist of one warehouse: {key: {label, decision, count[, extra]}}."""
    from ext.models import (ApiKey, CarrierAccount, FeeEntry, LabelPurchase, Manifest, PlatformConnection, ReturnOrder,
                            ReturnUnit, WebhookSubscription)
    waves = db.scalars(select(PickWave.id).where(PickWave.tenant_id == tenant_id, PickWave.status.in_(["released", "picking"]))).all()
    reserved = _count(db, select(func.coalesce(func.sum(PickAllocation.quantity - PickAllocation.picked_qty), 0)).where(
        PickAllocation.wave_id.in_(list(waves) or [""]))) if waves else 0
    returns = _count(db, select(func.count(ReturnOrder.id)).where(ReturnOrder.tenant_id == tenant_id,
                                                                  ReturnOrder.status.notin_(["completed", "cancelled"])))
    units = _count(db, select(func.count(ReturnUnit.id)).where(ReturnUnit.tenant_id == tenant_id, ReturnUnit.mode == "A",
                                                               ReturnUnit.status.notin_(["released", "cancelled"])))
    fees = db.execute(select(func.count(FeeEntry.id), func.coalesce(func.sum(FeeEntry.amount_minor), 0)).where(
        FeeEntry.tenant_id == tenant_id, FeeEntry.status == "posted", FeeEntry.statement_id.is_(None))).one()
    # the ids to void one by one (console 「待作废的卖家费用」 or POST /api/v2/fees/{id}/void, a reason each)
    fee_ids = list(db.scalars(select(FeeEntry.id).where(FeeEntry.tenant_id == tenant_id, FeeEntry.status == "posted",
                                                         FeeEntry.statement_id.is_(None))
                              .order_by(FeeEntry.occurred_on, FeeEntry.created_at, FeeEntry.id)).all())
    accounts = _count(db, select(func.count(func.distinct(CarrierAccount.id))).join(
        LabelPurchase, LabelPurchase.account_id == CarrierAccount.id).where(
        CarrierAccount.tenant_id == tenant_id, CarrierAccount.active.is_(True), LabelPurchase.status == "bought"))
    counts = {
        "open_waves": (len(waves), {"reserved_units": reserved}),
        "mode_a_returns": (returns + units, {"return_orders": returns, "return_units_mode_a": units}),
        "open_manifests": (_count(db, select(func.count(Manifest.id)).where(Manifest.tenant_id == tenant_id, Manifest.status == "open")), {}),
        "unreconciled_fees": (int(fees[0] or 0), {"amount_minor": int(fees[1] or 0), "fee_ids": fee_ids}),
        "platform_connections": (_count(db, select(func.count(PlatformConnection.id)).where(
            PlatformConnection.tenant_id == tenant_id, PlatformConnection.status.in_(["active", "error", "pending"]))), {}),
        "webhook_subscriptions": (_count(db, select(func.count(WebhookSubscription.id)).where(
            WebhookSubscription.tenant_id == tenant_id, WebhookSubscription.active.is_(True))), {}),
        "api_keys": (_count(db, select(func.count(ApiKey.id)).where(ApiKey.tenant_id == tenant_id, ApiKey.active.is_(True))), {}),
        "carrier_accounts": (accounts, {}),
        "client_users": (_count(db, select(func.count(User.id)).where(User.tenant_id == tenant_id, User.role == "client",
                                                                      User.active.is_(True), ~User.username.startswith("svc:"))), {}),
    }
    return {key: {"label": ITEMS[key][0], "decision": ITEMS[key][1], "count": n, **extra} for key, (n, extra) in counts.items()}


def fee_ids_note(item: dict, limit: int = 20) -> str:
    """「（费用 id：a，b … 等 N 条）」 for the unreconciled_fees item (exception text); '' for every other item."""
    ids = item.get("fee_ids") or []
    if not ids:
        return ""
    return "（费用 id：" + "，".join(ids[:limit]) + (f" … 共 {len(ids)} 条" if len(ids) > limit else "") + "）"


def tenant_report(db: Session, tenant: Tenant) -> dict:
    mode, category = production_mode(db, tenant)
    items = tenant_items(db, tenant.id)
    open_items = sorted(k for k, v in items.items() if v["count"])
    return {"slug": tenant.slug, "name": tenant.name, "wms_mode": tenant.wms_mode or "", "active": not main.tenant_inactive(tenant),
            "production_mode": mode, "category": category, "category_label": CATEGORIES[category],
            "items": items, "open_items": open_items, "clean": not open_items}


def report(db: Session, slug: Optional[str] = None) -> list[dict]:
    """Every warehouse of this deployment (or one slug), ordered by slug."""
    stmt = select(Tenant).order_by(Tenant.slug)
    if slug:
        stmt = stmt.where(Tenant.slug == slug.strip().lower())
    return [tenant_report(db, t) for t in db.scalars(stmt).all()]


def render_text(rows: list[dict]) -> str:
    """The report as Chinese text for the go-live decision."""
    out = ["WMS 模式切换报告（只读）", f"仓库数：{len(rows)}；有待决定事项的：{sum(1 for r in rows if not r['clean'])}", ""]
    for r in rows:
        head = f"■ {r['slug']}（{r['name']}）存的模式：{r['wms_mode'] or '空'} → 上线后：{r['production_mode']} · {r['category_label']}"
        out.append(head + ("" if r["active"] else " · 已停用"))
        if r["clean"]:
            out.append("  没有待决定的事项。")
        for key in r["open_items"]:
            item = r["items"][key]
            extra = {k: v for k, v in item.items() if k not in ("label", "decision", "count") and not isinstance(v, list)}
            more = "（" + "，".join(f"{k}={v}" for k, v in extra.items()) + "）" if extra else ""
            out.append(f"  - {item['label']}：{item['count']}{more}　决定：{item['decision']}")
            if item.get("fee_ids"):
                out.append("    要作废的费用 id：" + "，".join(item["fee_ids"]))
        out.append("")
    out.append("规则：单据按建单时的行为走完；每一项都有决定后才上线 0.10。")
    return "\n".join(out)
