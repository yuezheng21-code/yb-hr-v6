"""Immutable SOP revisions (P0-5).

The SopDocument row is the working copy (草稿): PUT /personnel/sop/{id} edits it. Readers, acknowledgements, the
dispatch gate and frozen jobs only ever see published SopRevision rows: POST /personnel/sop/{id}/publish snapshots the
working copy (text, attached file, step images) into the next revision with its SHA-256; a revision is never changed
or deleted (models.qualification guards the ORM). A SOP from before this version gets revision 1 from its row as it
stands (backfill_legacy), and the acknowledgements of that version are linked to it.

Change classes: minor (wording, pictures) keeps earlier acknowledgements valid; major (criteria, test steps, grade
definitions) and safety (electrical, lithium batteries, forklifts — new written Unterweisung) require everyone to
acknowledge again. The baseline is the latest major / safety revision (or the first one).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.personnel import FileBlob, SopAck, SopDocument, SopMedia
from backend.models.qualification import SOP_CHANGE_CLASSES, SopBinding, SopRevision

CHANGE_CLASS_LABELS = {"minor": "小改（措辞、图片）", "major": "大改（判定标准、测试步骤、等级定义）", "safety": "安全相关（电气、锂电池、叉车）"}
REACK_CLASSES = ("major", "safety")

# SOP templates the system seeds (backend/seed/reverse_sops.py) are working copies without any revision, created by this
# author. Readers, acknowledgements, bindings, the dispatch gate and the WMS downlink only ever see published revisions,
# so a template stays invisible to workers until a QA lead reviews, adjusts and publishes it (POST /sop/{id}/publish).
# backfill_legacy must therefore never turn a template into revision 1 by itself. created_by is set once on creation
# and never edited, so the mark survives every draft edit (title, category, active, code).
TEMPLATE_AUTHOR = "系统模板"


def is_template(sop: SopDocument) -> bool:
    return (sop.created_by or "") == TEMPLATE_AUTHOR


def sop_code(sop: SopDocument) -> str:
    return (sop.code or "").strip().upper() or f"SOP-{sop.id}"


def _blob_sha(db: Session, file_id: Optional[int]) -> Optional[str]:
    if not file_id:
        return None
    blob = db.get(FileBlob, file_id)
    return blob.sha256 if blob else None


def media_snapshot(db: Session, sop: SopDocument) -> list[dict]:
    rows = db.scalars(select(SopMedia).where(SopMedia.sop_id == sop.id).order_by(SopMedia.id)).all()
    return [{"id": m.id, "file_id": m.file_id, "step_key": m.step_key, "caption": m.caption, "sha256": _blob_sha(db, m.file_id)}
            for m in rows]


def _payload(db: Session, sop: SopDocument, media: list[dict]) -> dict:
    return {"code": sop_code(sop), "title": sop.title or "", "category": sop.category or "", "language": sop.language or "",
            "warehouse_code": sop.warehouse_code or "", "description": sop.description or "", "content": sop.content or "",
            "file_sha256": _blob_sha(db, sop.file_id),
            "media": [[m["step_key"] or "", m["caption"] or "", m["sha256"] or ""] for m in media]}


def content_hash(payload: dict) -> str:
    """SHA-256 of the canonical JSON of what a reader sees (text, attached file and images by their own SHA-256)."""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def draft_hash(db: Session, sop: SopDocument) -> str:
    return content_hash(_payload(db, sop, media_snapshot(db, sop)))


def revisions(db: Session, sop_id: int) -> list[SopRevision]:
    return list(db.scalars(select(SopRevision).where(SopRevision.sop_id == sop_id).order_by(SopRevision.revision_no)).all())


def current_revision(db: Session, sop_id: int) -> Optional[SopRevision]:
    return db.scalar(select(SopRevision).where(SopRevision.sop_id == sop_id).order_by(SopRevision.revision_no.desc()).limit(1))


def ack_baseline(db: Session, sop_id: int) -> Optional[SopRevision]:
    """The revision everyone must have acknowledged (or a later one): the latest major / safety revision, else the first."""
    rev = db.scalar(select(SopRevision).where(SopRevision.sop_id == sop_id, SopRevision.change_class.in_(REACK_CLASSES))
                    .order_by(SopRevision.revision_no.desc()).limit(1))
    return rev or db.scalar(select(SopRevision).where(SopRevision.sop_id == sop_id).order_by(SopRevision.revision_no).limit(1))


def _next_label(db: Session, sop_id: int, revision_no: int) -> str:
    taken = set(db.scalars(select(SopRevision.version_label).where(SopRevision.sop_id == sop_id)).all())
    taken |= set(db.scalars(select(SopAck.version).where(SopAck.sop_id == sop_id, SopAck.revision_id.is_(None))).all())
    label = str(revision_no)
    return label if label not in taken else f"R{revision_no}"


def _snapshot(db: Session, sop: SopDocument, revision_no: int, label: str, change_class: str, note: Optional[str],
              actor: str, at: Optional[datetime] = None) -> SopRevision:
    media = media_snapshot(db, sop)
    return SopRevision(sop_id=sop.id, revision_no=revision_no, version_label=label[:20], sop_code=sop_code(sop),
                       title=sop.title, category=sop.category or "process", language=sop.language or "zh",
                       warehouse_code=sop.warehouse_code, description=sop.description, content=sop.content,
                       file_id=sop.file_id, media_json=json.dumps(media, ensure_ascii=False),
                       content_sha256=content_hash(_payload(db, sop, media)), change_class=change_class,
                       change_note=(note or "").strip()[:500] or None, published_by=(actor or "系统")[:100],
                       published_at=at or datetime.utcnow())


def backfill_legacy(db: Session, sop_ids: Optional[list[int]] = None) -> int:
    """SOPs without any revision (created before revisions existed) get revision 1 from their row as it stands, labelled
    with their old free-text version; acknowledgements of that version are linked to it. Idempotent; a concurrent
    backfill of the same SOP loses the unique (sop_id, revision_no) race quietly. Seeded templates (is_template) are
    skipped: nobody ever read them, they wait for a QA lead to publish them."""
    stmt = select(SopDocument).where(~exists().where(SopRevision.sop_id == SopDocument.id),
                                     or_(SopDocument.created_by.is_(None), SopDocument.created_by != TEMPLATE_AUTHOR))
    if sop_ids is not None:
        stmt = stmt.where(SopDocument.id.in_(list(sop_ids) or [-1]))
    done = 0
    for sop in db.scalars(stmt).all():
        try:
            with db.begin_nested():
                rev = _snapshot(db, sop, 1, sop.version or "1.0", "major", "系统迁移：发布修订表之前的版本",
                                sop.created_by or "系统迁移", sop.updated_at or sop.created_at)
                db.add(rev)
                db.flush()
                for ack in db.scalars(select(SopAck).where(SopAck.sop_id == sop.id, SopAck.version == rev.version_label,
                                                           SopAck.revision_id.is_(None))).all():
                    ack.revision_id = rev.id
                db.flush()
            done += 1
        except IntegrityError:
            continue
    return done


def publish(db: Session, sop: SopDocument, actor: str, change_class: str, note: Optional[str] = None) -> SopRevision:
    """The working copy becomes the next immutable revision. Refused when nothing changed since the current one.
    Callers publishing an existing SOP run backfill_legacy first (a new SOP's first publish must not be mistaken for a
    legacy one)."""
    if change_class not in SOP_CHANGE_CLASSES:
        raise HTTPException(400, "请选择改版类别：小改 / 大改 / 安全相关")
    current = current_revision(db, sop.id)
    if current is not None and current.content_sha256 == draft_hash(db, sop):
        raise HTTPException(409, f"草稿和当前版本（第 {current.revision_no} 版）内容一样，不需要发布")
    if not sop.file_id and not (sop.content or "").strip():
        raise HTTPException(400, "请填写 SOP 正文")
    no = (current.revision_no if current else 0) + 1
    rev = _snapshot(db, sop, no, _next_label(db, sop.id, no), change_class if current else "major", note, actor)
    db.add(rev)
    db.flush()
    sop.version = rev.version_label
    return rev


def revision_dict(rev: Optional[SopRevision], with_content: bool = False) -> Optional[dict]:
    if rev is None:
        return None
    out = {"id": rev.id, "sop_id": rev.sop_id, "revision_no": rev.revision_no, "version_label": rev.version_label,
           "sop_code": rev.sop_code, "title": rev.title, "content_sha256": rev.content_sha256, "change_class": rev.change_class,
           "change_class_label": CHANGE_CLASS_LABELS.get(rev.change_class, rev.change_class), "change_note": rev.change_note,
           "published_by": rev.published_by, "published_at": rev.published_at.isoformat() if rev.published_at else None,
           "file_id": rev.file_id}
    if with_content:
        out.update({"category": rev.category, "language": rev.language, "warehouse_code": rev.warehouse_code,
                    "description": rev.description, "content": rev.content, "media": revision_media(rev)})
    return out


def revision_media(rev: SopRevision) -> list[dict]:
    try:
        items = json.loads(rev.media_json or "[]")
        return items if isinstance(items, list) else []
    except (TypeError, json.JSONDecodeError):
        return []


# ── acknowledgements ────────────────────────────────────────────────────────

def _ack_owner_filter(employee: Optional[Employee], user_id: Optional[int]):
    conds = []
    if employee is not None:
        conds.append(SopAck.employee_id == employee.id)
        if employee.user_id:
            conds.append(SopAck.user_id == employee.user_id)
    if user_id:
        conds.append(SopAck.user_id == user_id)
    return or_(*conds) if conds else None


def acked_revision_nos(db: Session, sop_id: int, employee: Optional[Employee] = None, user_id: Optional[int] = None) -> set[int]:
    owner = _ack_owner_filter(employee, user_id)
    if owner is None:
        return set()
    return set(db.scalars(select(SopRevision.revision_no).join(SopAck, SopAck.revision_id == SopRevision.id)
                          .where(SopAck.sop_id == sop_id, owner)).all())


def has_acknowledged(db: Session, sop_id: int, employee: Optional[Employee] = None, user_id: Optional[int] = None) -> bool:
    """Acknowledged the baseline revision or a later one (own account, or a paper acknowledgement recorded for them)."""
    base = ack_baseline(db, sop_id)
    if base is None:
        return True   # nothing published: nothing to acknowledge
    return any(no >= base.revision_no for no in acked_revision_nos(db, sop_id, employee, user_id))


def record_ack(db: Session, sop: SopDocument, rev: SopRevision, *, display_name: str, user_id: Optional[int] = None,
               employee: Optional[Employee] = None, method: str = "self", recorded_by: Optional[str] = None,
               evidence_file_id: Optional[int] = None) -> tuple[SopAck, bool]:
    """One acknowledgement per person and revision (idempotent). Returns (row, created)."""
    owner = _ack_owner_filter(employee, user_id)
    existing = db.scalar(select(SopAck).where(SopAck.revision_id == rev.id, owner).limit(1)) if owner is not None else None
    if existing is not None:
        if method == "paper" and evidence_file_id and not existing.evidence_file_id:
            existing.evidence_file_id, existing.recorded_by = evidence_file_id, recorded_by
        return existing, False
    row = SopAck(sop_id=sop.id, user_id=user_id, employee_id=employee.id if employee else None, display_name=display_name[:100],
                 version=rev.version_label, revision_id=rev.id, method=method, recorded_by=recorded_by,
                 evidence_file_id=evidence_file_id)
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        # an old SQLite development database keeps sop_acks.user_id NOT NULL (PostgreSQL is relaxed at startup)
        raise HTTPException(409, "这个数据库还不能保存没有系统账号的确认记录（旧版 SQLite 开发库）：请重建开发库，生产库（PostgreSQL）不受影响")
    return row, True


def ack_counts(db: Session, sop_ids: list[int]) -> dict[int, int]:
    """People who acknowledged the baseline revision or a later one, per SOP."""
    out = {}
    for sop_id in sop_ids:
        base = ack_baseline(db, sop_id)
        if base is None:
            out[sop_id] = 0
            continue
        rows = db.execute(select(SopAck.user_id, SopAck.employee_id).join(SopRevision, SopRevision.id == SopAck.revision_id)
                          .where(SopAck.sop_id == sop_id, SopRevision.revision_no >= base.revision_no)).all()
        out[sop_id] = len({(f"u{u}" if u else f"e{e}") for u, e in rows})
    return out


# ── bindings (which SOP applies to a work package / operation type) ─────────

def bound_sops(db: Session, work_package_id: Optional[int], operation_type_id: Optional[int]) -> list[tuple[SopBinding, SopDocument]]:
    """Active SOPs bound to this work package and / or operation type, most specific first: bound to both, then to the
    package, then to the operation type. A binding with both set applies only where both match."""
    if not work_package_id and not operation_type_id:
        return []
    rows = db.execute(select(SopBinding, SopDocument).join(SopDocument, SopDocument.id == SopBinding.sop_id)
                      .where(SopDocument.is_active == True,  # noqa: E712
                             or_(SopBinding.work_package_id.is_(None), SopBinding.work_package_id == (work_package_id or -1)),
                             or_(SopBinding.operation_type_id.is_(None), SopBinding.operation_type_id == (operation_type_id or -1)))
                      .order_by(SopBinding.id)).all()
    rank = lambda b: (0 if b.work_package_id and b.operation_type_id else 1 if b.work_package_id else 2)  # noqa: E731
    seen, out = set(), []
    for binding, sop in sorted(rows, key=lambda r: (rank(r[0]), r[0].id)):
        if sop.id not in seen:
            seen.add(sop.id)
            out.append((binding, sop))
    return out


def current_revision_for(db: Session, work_package_id: Optional[int], operation_type_id: Optional[int]) -> Optional[tuple[int, str, int, str]]:
    """The SOP revision to freeze on a job / work order: (revision_id, sop_code, revision_no, content_sha256) of the
    current revision of the most specific bound SOP (see bound_sops), or None when no published SOP is bound."""
    for _, sop in bound_sops(db, work_package_id, operation_type_id):
        rev = current_revision(db, sop.id)
        if rev is not None:
            return rev.id, rev.sop_code, rev.revision_no, rev.content_sha256
    return None


def current_revisions_for(db: Session, work_package_id: Optional[int], operation_type_id: Optional[int]) -> list[SopRevision]:
    """Current revision of every bound SOP (the gate checks all of them; current_revision_for freezes the first)."""
    out = []
    for _, sop in bound_sops(db, work_package_id, operation_type_id):
        rev = current_revision(db, sop.id)
        if rev is not None:
            out.append(rev)
    return out


def binding_count(db: Session, sop_id: int) -> int:
    return db.scalar(select(func.count(SopBinding.id)).where(SopBinding.sop_id == sop_id)) or 0
