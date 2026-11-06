"""界面翻译 /api/v1/i18n — the dictionary the run-time translator applies, the strings it reports back,
and the admin tools: translate what is missing with the AI provider, edit, approve, import / export.

Chinese is the source language. A string with numbers is stored with {0}, {1} … in place of the numbers, so one
translation serves "本月在审 3 条" and "本月在审 12 条"."""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.ui_translation import UiSource, UiTranslation
from backend.models.user import User
from backend.services import ai_provider

router = APIRouter(prefix="/api/v1/i18n", tags=["i18n"])
LANGS = ["en", "de", "ar", "tr", "pl", "hu", "vi"]
ADMIN = {"admin", "hr"}
CJK = re.compile(r"[一-鿿]")
NUM = re.compile(r"\d[\d.,:/-]*")
SEED_DIR = Path(__file__).resolve().parents[1] / "seed"
BATCH = 60

_cache: dict[tuple[str, bool], tuple[float, dict]] = {}
_lock = threading.Lock()


def templated(text: str) -> str:
    """'本月在审 3 条 · 2026-10' → '本月在审 {0} 条 · {1}'."""
    n = 0
    def sub(_):
        nonlocal n
        s = "{%d}" % n
        n += 1
        return s
    return NUM.sub(sub, text).strip()


def invalidate(lang: Optional[str] = None) -> None:
    with _lock:
        if lang:
            _cache.pop((lang, False), None)
            _cache.pop((lang, True), None)
        else:
            _cache.clear()


def dictionary(db: Session, lang: str, approved_only: bool = False) -> dict[str, str]:
    cache_key = (lang, approved_only)
    with _lock:
        hit = _cache.get(cache_key)
        if hit and time.time() - hit[0] < 300:
            return hit[1]
    rows = db.execute(select(UiSource.text, UiTranslation.text).join(UiTranslation, UiTranslation.source_id == UiSource.id)
                      .where(UiTranslation.lang == lang,
                             UiTranslation.approved.is_(True) if approved_only else True)).all()
    d = {src: tr for src, tr in rows}
    with _lock:
        _cache[cache_key] = (time.time(), d)
    return d


def seed(db: Session) -> dict:
    """Load the extracted source strings and the hand-made core translations once (never overwrite edits)."""
    added_sources = added_tr = 0
    existing = {t for (t,) in db.execute(select(UiSource.text)).all()}
    strings_file = SEED_DIR / "ui_strings.json"
    if strings_file.exists():
        for text in json.loads(strings_file.read_text(encoding="utf-8")):
            if text not in existing and len(text) <= 500:
                db.add(UiSource(text=text, origin="source", hits=0))
                existing.add(text)
                added_sources += 1
        db.flush()
    core_file = SEED_DIR / "ui_translations_core.json"
    if core_file.exists():
        core = json.loads(core_file.read_text(encoding="utf-8"))
        ids = {t: i for i, t in db.execute(select(UiSource.id, UiSource.text)).all()}
        have = {(sid, lang) for sid, lang in db.execute(select(UiTranslation.source_id, UiTranslation.lang)).all()}
        for src, per_lang in core.items():
            sid = ids.get(src)
            if sid is None:
                row = UiSource(text=src, origin="seed", hits=0)
                db.add(row)
                db.flush()
                sid, ids[src] = row.id, row.id
                added_sources += 1
            for lang, text in per_lang.items():
                if (sid, lang) not in have and text:
                    db.add(UiTranslation(source_id=sid, lang=lang, text=text, provider="seed", approved=True, updated_by="system"))
                    have.add((sid, lang))
                    added_tr += 1
    invalidate()
    return {"sources": added_sources, "translations": added_tr}


# ── run time ───────────────────────────────────────────────────────────────
@router.get("/{lang}")
def get_dictionary(lang: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if lang not in LANGS:
        raise HTTPException(404, "没有这个语言")
    return {"lang": lang, "entries": dictionary(db, lang, approved_only=True)}


class ReportIn(BaseModel):
    texts: list[str] = Field(..., max_length=200)
    page: str = Field("", max_length=120)


@router.post("/report")
def report(body: ReportIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The translator saw Chinese it has no translation for → remember it so the admin can translate it."""
    added = 0
    for raw in body.texts:
        raw = raw.strip()[:500]
        if not CJK.search(raw) or len(raw) < 1 or len(raw) > 160:
            continue
        # the exact text may already be a source (digits written in the source code); else store the template
        row = db.scalar(select(UiSource).where(UiSource.text == raw))
        text = raw if row is not None else templated(raw)
        if row is None:
            row = db.scalar(select(UiSource).where(UiSource.text == text))
        if row is None:
            db.add(UiSource(text=text, origin="runtime", page=body.page[:120] or None))
            added += 1
        else:
            row.hits = (row.hits or 0) + 1
    db.commit()
    return {"added": added}


# ── admin ──────────────────────────────────────────────────────────────────
def _admin(user: User) -> None:
    if user.role not in ADMIN:
        raise HTTPException(403, "只有管理员和人事可以维护界面翻译")


@router.get("/admin/stats")
def stats(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    total = db.scalar(select(func.count(UiSource.id))) or 0
    per = {}
    for lang in LANGS:
        n = db.scalar(select(func.count(UiTranslation.id)).where(UiTranslation.lang == lang)) or 0
        appr = db.scalar(select(func.count(UiTranslation.id)).where(UiTranslation.lang == lang, UiTranslation.approved.is_(True))) or 0
        per[lang] = {"translated": n, "approved": appr, "missing": total - n}
    p, reason = ai_provider.provider()
    return {"sources": total, "runtime_sources": db.scalar(select(func.count(UiSource.id)).where(UiSource.origin == "runtime")) or 0,
            "languages": per, "provider": p, "provider_label": ai_provider.PROVIDERS[p]["label"] if p in ai_provider.PROVIDERS else p,
            "model": ai_provider.model_name(p) if p else None, "provider_reason": reason}


@router.get("/admin/entries")
def entries(lang: str = Query("en"), q: Optional[str] = None, missing: bool = False, limit: int = Query(200, le=1000),
            user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    stmt = select(UiSource, UiTranslation).outerjoin(UiTranslation, (UiTranslation.source_id == UiSource.id) & (UiTranslation.lang == lang))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(UiSource.text.ilike(like) | UiTranslation.text.ilike(like))
    if missing:
        stmt = stmt.where(UiTranslation.id.is_(None))
    rows = db.execute(stmt.order_by(UiSource.hits.desc(), UiSource.id).limit(limit)).all()
    return [{"source_id": s.id, "source": s.text, "origin": s.origin, "hits": s.hits, "page": s.page,
             "text": t.text if t else None, "provider": t.provider if t else None, "approved": bool(t.approved) if t else False} for s, t in rows]


class EntryIn(BaseModel):
    source_id: int
    lang: str = Field(..., pattern="^(en|de|ar|tr|pl|hu|vi)$")
    text: str = Field(..., min_length=1, max_length=800)
    approved: bool = True


@router.put("/admin/entries")
def put_entry(body: EntryIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    if db.get(UiSource, body.source_id) is None:
        raise HTTPException(404, "源文本不存在")
    row = db.scalar(select(UiTranslation).where(UiTranslation.source_id == body.source_id, UiTranslation.lang == body.lang))
    if row is None:
        row = UiTranslation(source_id=body.source_id, lang=body.lang)
        db.add(row)
    row.text, row.approved, row.provider, row.updated_by = body.text.strip(), body.approved, "human", user.username
    db.commit()
    invalidate(body.lang)
    return {"ok": True}


class TranslateIn(BaseModel):
    langs: list[str] = Field(default_factory=lambda: ["en", "de", "ar"])
    limit: int = Field(300, ge=1, le=2000)   # strings per language per call (free tiers are rate-limited)


@router.post("/admin/translate")
def translate_missing(body: TranslateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Translate what has no translation yet, in batches, with the configured provider. Stops at the first provider
    error and reports how far it got, so a rate limit just means 'click again later'."""
    _admin(user)
    p, reason = ai_provider.provider()
    if p is None:
        raise HTTPException(400, reason)
    done: dict[str, int] = {}
    note = ""
    for lang in body.langs:
        if lang not in LANGS:
            continue
        missing = db.execute(select(UiSource).outerjoin(UiTranslation, (UiTranslation.source_id == UiSource.id) & (UiTranslation.lang == lang))
                             .where(UiTranslation.id.is_(None)).order_by(UiSource.hits.desc(), UiSource.id).limit(body.limit)).scalars().all()
        n = 0
        for i in range(0, len(missing), BATCH):
            chunk = missing[i:i + BATCH]
            try:
                result, model = ai_provider.translate_batch([s.text for s in chunk], lang)
            except ai_provider.ProviderError as exc:
                note = f"{lang}: 在第 {n} 条后停下——{exc}"
                break
            by_text = {s.text: s for s in chunk}
            for src, tr in result.items():
                s = by_text.get(src)
                if s is None:
                    continue
                db.add(UiTranslation(source_id=s.id, lang=lang, text=tr[:800], provider=f"ai:{model}"[:40], approved=False, updated_by=user.username))
                n += 1
            db.commit()
        done[lang] = n
        invalidate(lang)
        if note:
            break
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="ui_translate", target_table="ui_translations",
                    detail=f"{p}: {done}" + (f" · {note}" if note else "")))
    db.commit()
    return {"provider": p, "done": done, "note": note}


@router.get("/admin/export")
def export(lang: str = Query("en"), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    return dictionary(db, lang)


class ImportIn(BaseModel):
    lang: str = Field(..., pattern="^(en|de|ar|tr|pl|hu|vi)$")
    entries: dict[str, str]
    approved: bool = True


@router.post("/admin/import")
def import_entries(body: ImportIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Bring back an exported dictionary (after a translator corrected it in a spreadsheet)."""
    _admin(user)
    n = 0
    for src, text in body.entries.items():
        src, text = templated(src)[:500], (text or "").strip()[:800]
        if not src or not text:
            continue
        s = db.scalar(select(UiSource).where(UiSource.text == src))
        if s is None:
            s = UiSource(text=src, origin="runtime", hits=0)
            db.add(s)
            db.flush()
        row = db.scalar(select(UiTranslation).where(UiTranslation.source_id == s.id, UiTranslation.lang == body.lang))
        if row is None:
            row = UiTranslation(source_id=s.id, lang=body.lang)
            db.add(row)
        row.text, row.approved, row.provider, row.updated_by = text, body.approved, "human", user.username
        n += 1
    db.commit()
    invalidate(body.lang)
    return {"imported": n}
