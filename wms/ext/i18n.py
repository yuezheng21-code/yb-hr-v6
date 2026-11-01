"""界面翻译 for the warehouse pages (/api/v2/i18n): the same run-time dictionary approach as the HR side.

Chinese is the source language. The pages report the Chinese they could not translate; the warehouse admin
translates what is missing with the AI provider (Gemini free tier / Claude) in 系统设置 and corrects by hand.
Dictionaries are per tenant so every warehouse can word things its own way; a small built-in core covers the menus."""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, DateTime, Integer, String, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from main import Base, User, current_user, db_session, require_roles
from ext import ai_provider

router = APIRouter(prefix="/api/v2/i18n", tags=["i18n"])
LANGS = ["en", "de", "ar", "pl", "tr"]
CJK = re.compile(r"[一-鿿]")
NUM = re.compile(r"\d[\d.,:/-]*")
BATCH = 60
_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_lock = threading.Lock()


class WmsUiString(Base):
    __tablename__ = "wms_ui_strings"
    __table_args__ = (UniqueConstraint("tenant_id", "text", name="uq_wms_ui_string"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    text: Mapped[str] = mapped_column(String(500), nullable=False)
    page: Mapped[Optional[str]] = mapped_column(String(60))
    hits: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class WmsUiTranslation(Base):
    __tablename__ = "wms_ui_translations"
    __table_args__ = (UniqueConstraint("string_id", "lang", name="uq_wms_ui_translation"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    string_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    lang: Mapped[str] = mapped_column(String(5), nullable=False, index=True)
    text: Mapped[str] = mapped_column(String(800), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), default="ai")
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# Built-in core: menus and the words every page uses (en / de; ar comes from the AI run).
CORE: dict[str, dict[str, str]] = {
    "应用中心": {"en": "App center", "de": "App-Center"}, "实时作业看板": {"en": "Live work board", "de": "Live-Board"},
    "数据看板": {"en": "Data board", "de": "Datenboard"}, "异常中心": {"en": "Exception centre", "de": "Störungszentrale"},
    "入仓预约": {"en": "Inbound booking", "de": "Anlieferungstermin"}, "月台实时监控": {"en": "Dock monitor", "de": "Rampenmonitor"},
    "入库单 / 收货": {"en": "ASN / receiving", "de": "Avis / Wareneingang"}, "无预报来货": {"en": "Unannounced arrivals", "de": "Unavisierte Anlieferung"},
    "上架任务": {"en": "Putaway tasks", "de": "Einlagerungsaufgaben"}, "快拆柜": {"en": "Transload containers", "de": "Umschlagcontainer"},
    "出库计划": {"en": "Outbound plans", "de": "Versandplanung"}, "装车记录": {"en": "Loading records", "de": "Verladungen"},
    "统计对比": {"en": "Statistics", "de": "Statistik"}, "订单 / 审单": {"en": "Orders / review", "de": "Aufträge / Prüfung"},
    "波次拣货": {"en": "Wave picking", "de": "Wellenkommissionierung"}, "打包复核": {"en": "Pack check", "de": "Packkontrolle"},
    "出库交接": {"en": "Carrier handover", "de": "Übergabe an Spediteur"}, "退货 / 无主件": {"en": "Returns / unclaimed", "de": "Retouren / unbekannt"},
    "增值服务": {"en": "Value-added services", "de": "Mehrwertdienste"}, "库存查询": {"en": "Stock", "de": "Bestand"},
    "库存操作": {"en": "Stock operations", "de": "Bestandsvorgänge"}, "盘点": {"en": "Counts", "de": "Inventur"},
    "盘点差异审核": {"en": "Count variance review", "de": "Inventurdifferenzen prüfen"}, "报表": {"en": "Reports", "de": "Berichte"},
    "客户 / 预付余额": {"en": "Clients / prepaid balance", "de": "Kunden / Guthaben"}, "报价": {"en": "Prices", "de": "Preise"},
    "账单": {"en": "Statements", "de": "Abrechnungen"}, "商品资料": {"en": "SKU master", "de": "Artikelstamm"},
    "库位管理": {"en": "Locations", "de": "Lagerplätze"}, "库位架构图": {"en": "Location map", "de": "Lagerplatzplan"},
    "补货": {"en": "Replenishment", "de": "Nachschub"}, "ERP 作业指令": {"en": "ERP work tasks", "de": "ERP-Arbeitsaufträge"},
    "批量导入导出": {"en": "Bulk import / export", "de": "Import / Export"}, "操作历史": {"en": "History", "de": "Verlauf"},
    "系统设置": {"en": "Settings", "de": "Einstellungen"}, "打印机 / 标签": {"en": "Printers / labels", "de": "Drucker / Etiketten"},
    "集成": {"en": "Integrations", "de": "Integrationen"}, "退出": {"en": "Sign out", "de": "Abmelden"},
    "返回": {"en": "Back", "de": "Zurück"}, "怎么做": {"en": "How to", "de": "So geht's"}, "收起说明": {"en": "Hide steps", "de": "Ausblenden"},
    "✦ 问助手": {"en": "✦ Ask the assistant", "de": "✦ Assistent fragen"}, "现在做": {"en": "Do now", "de": "Jetzt"},
    "断点": {"en": "Blocked", "de": "Blockiert"}, "堵点": {"en": "Backlog", "de": "Stau"}, "去处理": {"en": "Go", "de": "Erledigen"},
    "这个流程本期已经走完。": {"en": "This process is complete for the period.", "de": "Dieser Ablauf ist abgeschlossen."},
    "提问": {"en": "Ask", "de": "Fragen"}, "关闭": {"en": "Close", "de": "Schließen"}, "复制答案": {"en": "Copy answer", "de": "Antwort kopieren"},
    "暂无数据": {"en": "No data", "de": "Keine Daten"}, "加载中…": {"en": "Loading…", "de": "Lädt…"}, "查询": {"en": "Search", "de": "Suchen"},
    "详情": {"en": "Details", "de": "Details"}, "保存": {"en": "Save", "de": "Speichern"}, "取消": {"en": "Cancel", "de": "Abbrechen"},
    "客户": {"en": "Client", "de": "Kunde"}, "状态": {"en": "Status", "de": "Status"}, "数量": {"en": "Quantity", "de": "Menge"},
    "入库流程": {"en": "Inbound process", "de": "Wareneingang"}, "出库流程": {"en": "Outbound process", "de": "Warenausgang"},
    "订单进度": {"en": "Order progress", "de": "Auftragsfortschritt"}, "入库预报": {"en": "Inbound ASN", "de": "Anlieferungsavis"},
    "下单发货": {"en": "Orders", "de": "Aufträge"}, "查库存": {"en": "Stock", "de": "Bestand"}, "看账单": {"en": "Statements", "de": "Abrechnungen"},
    "待我处理": {"en": "For me", "de": "Für mich"}, "界面翻译": {"en": "UI translations", "de": "Übersetzungen"},
}


def templated(text: str) -> str:
    n = 0
    def sub(_):
        nonlocal n
        s = "{%d}" % n
        n += 1
        return s
    return NUM.sub(sub, text).strip()


def invalidate(tenant: str, lang: Optional[str] = None) -> None:
    with _lock:
        for k in [k for k in _cache if k[0] == tenant and (lang is None or k[1] == lang)]:
            _cache.pop(k, None)


def dictionary(db: Session, tenant: str, lang: str) -> dict[str, str]:
    with _lock:
        hit = _cache.get((tenant, lang))
        if hit and time.time() - hit[0] < 300:
            return hit[1]
    rows = db.execute(select(WmsUiString.text, WmsUiTranslation.text).join(WmsUiTranslation, WmsUiTranslation.string_id == WmsUiString.id)
                      .where(WmsUiString.tenant_id == tenant, WmsUiTranslation.lang == lang)).all()
    d = {src: tr for src, tr in rows}
    for src, per in CORE.items():
        d.setdefault(src, per.get(lang)) if per.get(lang) else None
    d = {k: v for k, v in d.items() if v}
    with _lock:
        _cache[(tenant, lang)] = (time.time(), d)
    return d


@router.get("/{lang}")
def get_dictionary(lang: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    if lang not in LANGS:
        raise HTTPException(404, "Unknown language")
    return {"lang": lang, "entries": dictionary(db, user.tenant_id, lang)}


class ReportIn(BaseModel):
    texts: list[str] = Field(..., max_length=200)
    page: str = Field("", max_length=60)


@router.post("/report")
def report(body: ReportIn, user: User = Depends(current_user), db: Session = Depends(db_session)):
    added = 0
    for raw in body.texts:
        raw = raw.strip()[:500]
        if not CJK.search(raw) or len(raw) > 160:
            continue
        row = db.scalar(select(WmsUiString).where(WmsUiString.tenant_id == user.tenant_id, WmsUiString.text == raw))
        text = raw if row is not None else templated(raw)
        if row is None:
            row = db.scalar(select(WmsUiString).where(WmsUiString.tenant_id == user.tenant_id, WmsUiString.text == text))
        if row is None:
            db.add(WmsUiString(tenant_id=user.tenant_id, text=text, page=body.page or None))
            added += 1
        else:
            row.hits = (row.hits or 0) + 1
    db.commit()
    return {"added": added}


@router.get("/admin/stats")
def stats(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    total = db.scalar(select(func.count(WmsUiString.id)).where(WmsUiString.tenant_id == user.tenant_id)) or 0
    per = {}
    for lang in LANGS:
        n = db.scalar(select(func.count(WmsUiTranslation.id)).join(WmsUiString, WmsUiString.id == WmsUiTranslation.string_id)
                      .where(WmsUiString.tenant_id == user.tenant_id, WmsUiTranslation.lang == lang)) or 0
        per[lang] = {"translated": n, "missing": total - n, "core": sum(1 for v in CORE.values() if v.get(lang))}
    p, reason = ai_provider.provider()
    return {"sources": total, "languages": per, "provider": p, "provider_label": ai_provider.PROVIDERS[p]["label"] if p in ai_provider.PROVIDERS else p,
            "model": ai_provider.model_name(p) if p else None, "provider_reason": reason}


@router.get("/admin/entries")
def entries(lang: str = Query("en"), q: Optional[str] = None, missing: bool = False, limit: int = Query(200, le=1000),
            user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    stmt = (select(WmsUiString, WmsUiTranslation)
            .outerjoin(WmsUiTranslation, (WmsUiTranslation.string_id == WmsUiString.id) & (WmsUiTranslation.lang == lang))
            .where(WmsUiString.tenant_id == user.tenant_id))
    if q:
        stmt = stmt.where(WmsUiString.text.ilike(f"%{q}%") | WmsUiTranslation.text.ilike(f"%{q}%"))
    if missing:
        stmt = stmt.where(WmsUiTranslation.id.is_(None))
    rows = db.execute(stmt.order_by(WmsUiString.hits.desc(), WmsUiString.id).limit(limit)).all()
    return [{"id": s.id, "source": s.text, "page": s.page, "hits": s.hits, "text": t.text if t else None,
             "provider": t.provider if t else None, "approved": bool(t.approved) if t else False} for s, t in rows]


class EntryIn(BaseModel):
    id: int
    lang: str = Field(..., pattern="^(en|de|ar|pl|tr)$")
    text: str = Field(..., min_length=1, max_length=800)


@router.put("/admin/entries")
def put_entry(body: EntryIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    s = db.get(WmsUiString, body.id)
    if s is None or s.tenant_id != user.tenant_id:
        raise HTTPException(404, "Unknown string")
    row = db.scalar(select(WmsUiTranslation).where(WmsUiTranslation.string_id == s.id, WmsUiTranslation.lang == body.lang))
    if row is None:
        row = WmsUiTranslation(string_id=s.id, lang=body.lang)
        db.add(row)
    row.text, row.approved, row.provider = body.text.strip(), True, "human"
    db.commit()
    invalidate(user.tenant_id, body.lang)
    return {"ok": True}


class TranslateIn(BaseModel):
    langs: list[str] = Field(default_factory=lambda: ["en", "de", "ar"])
    limit: int = Field(300, ge=1, le=2000)


@router.post("/admin/translate")
def translate_missing(body: TranslateIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    p, reason = ai_provider.provider()
    if p is None:
        raise HTTPException(400, reason)
    done: dict[str, int] = {}
    note = ""
    for lang in [x for x in body.langs if x in LANGS]:
        missing = db.execute(select(WmsUiString).outerjoin(WmsUiTranslation, (WmsUiTranslation.string_id == WmsUiString.id) & (WmsUiTranslation.lang == lang))
                             .where(WmsUiString.tenant_id == user.tenant_id, WmsUiTranslation.id.is_(None))
                             .order_by(WmsUiString.hits.desc(), WmsUiString.id).limit(body.limit)).scalars().all()
        n = 0
        for i in range(0, len(missing), BATCH):
            chunk = missing[i:i + BATCH]
            try:
                result, model = ai_provider.translate_batch([s.text for s in chunk], lang)
            except ai_provider.ProviderError as exc:
                note = f"{lang}: stopped after {n} — {exc}"
                break
            by_text = {s.text: s for s in chunk}
            for src, tr in result.items():
                s = by_text.get(src)
                if s is not None:
                    db.add(WmsUiTranslation(string_id=s.id, lang=lang, text=tr[:800], provider=f"ai:{model}"[:40]))
                    n += 1
            db.commit()
        done[lang] = n
        invalidate(user.tenant_id, lang)
        if note:
            break
    return {"provider": p, "done": done, "note": note}


@router.get("/admin/export")
def export(lang: str = Query("en"), user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    return dictionary(db, user.tenant_id, lang)


class ImportIn(BaseModel):
    lang: str = Field(..., pattern="^(en|de|ar|pl|tr)$")
    entries: dict[str, str]


@router.post("/admin/import")
def import_entries(body: ImportIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    n = 0
    for src, text in body.entries.items():
        src, text = templated(src)[:500], (text or "").strip()[:800]
        if not src or not text:
            continue
        s = db.scalar(select(WmsUiString).where(WmsUiString.tenant_id == user.tenant_id, WmsUiString.text == src))
        if s is None:
            s = WmsUiString(tenant_id=user.tenant_id, text=src, hits=0)
            db.add(s)
            db.flush()
        row = db.scalar(select(WmsUiTranslation).where(WmsUiTranslation.string_id == s.id, WmsUiTranslation.lang == body.lang))
        if row is None:
            row = WmsUiTranslation(string_id=s.id, lang=body.lang)
            db.add(row)
        row.text, row.approved, row.provider = text, True, "human"
        n += 1
    db.commit()
    invalidate(user.tenant_id, body.lang)
    return {"imported": n}
