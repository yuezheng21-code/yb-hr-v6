"""Qualifications (P0-4, HR side) and immutable SOP revisions (P0-5).

Skill            — catalogue entry (code, family, levels 0–3, certificate rule, validity).
EmployeeSkill    — one assessment of one employee in one skill (level, validity, assessor, evidence). A new assessment
                   supersedes the previous active one; rows are never deleted (history = audit trail, ISO 9001 7.2).
SkillRequirement — what an operation type OR a work package needs (skill + minimum level). The dispatch gate
                   (backend/services/qualification.check_qualified) applies the union of both.
SopRevision      — a published SOP version, immutable: revision_no counts up per SOP, the snapshot (text / file /
                   images) and its SHA-256 never change (an ORM update / delete raises). Jobs and work orders freeze its id.
SopBinding       — which SOP applies to a work package and / or an operation type. The gate checks that everyone
                   dispatched has acknowledged the current revision (SopAck.revision_id) of every bound SOP.

Data rule (wms/EU_CROSS_BORDER_OPERATING_MODEL.md): nothing here carries SKUs, serials or end-customer data; the
snapshot for a WMS (services.qualification.snapshot_for_warehouse) carries emp_no, skill codes, levels, dates and
work package numbers only — no names, no certificate files, no health data.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import (Boolean, CheckConstraint, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint,
                        event)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

SKILL_FAMILIES = ("returns", "grading", "testing", "repair", "data", "forklift", "esd", "battery", "electrical",
                  "safety", "other")
EMPLOYEE_SKILL_STATUSES = ("active", "superseded", "revoked")
SOP_CHANGE_CLASSES = ("minor", "major", "safety")


class Skill(Base):
    __tablename__ = "skills"
    __table_args__ = (
        CheckConstraint("max_level BETWEEN 1 AND 3", name="ck_skill_max_level"),
        CheckConstraint("validity_months IS NULL OR validity_months > 0", name="ck_skill_validity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    name_de: Mapped[Optional[str]] = mapped_column(String(160))
    # returns / grading / testing / repair / data / forklift / esd / battery / electrical / safety / other
    family: Mapped[str] = mapped_column(String(20), nullable=False, default="other", index=True)
    # highest level this skill has: 3 = L0–L3 (在训 / 合格 / 熟练·带教·放行); 1 = a yes/no role (certificate + appointment)
    max_level: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    # True: only counts with a certificate / written appointment on file (EmployeeSkill.evidence_file_id)
    requires_certificate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # assessment / certificate validity: valid_until defaults to valid_from + this many months (None = no expiry)
    validity_months: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # where the rule comes from (a law / DGUV rule / customer standard), shown as written; "需确认" when unverified
    legal_note: Mapped[Optional[str]] = mapped_column(String(500))
    description: Mapped[Optional[str]] = mapped_column(String(1000))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class EmployeeSkill(Base):
    __tablename__ = "employee_skills"
    __table_args__ = (
        CheckConstraint("level BETWEEN 0 AND 3", name="ck_employee_skill_level"),
        CheckConstraint("valid_until IS NULL OR valid_until >= valid_from", name="ck_employee_skill_dates"),
        CheckConstraint("status IN ('active', 'superseded', 'revoked')", name="ck_employee_skill_status"),
        Index("ix_employee_skill_emp_status", "employee_id", "status"),
        Index("ix_employee_skill_skill_until", "skill_id", "valid_until"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True)
    skill_id: Mapped[int] = mapped_column(Integer, ForeignKey("skills.id", ondelete="RESTRICT"), nullable=False, index=True)
    level: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # who assessed (name as written on the assessment record); assessor_employee_id when the assessor is one of our
    # employees (then: not the person themselves, and holding L3 in this skill on the assessment day)
    assessed_by: Mapped[str] = mapped_column(String(100), nullable=False)
    assessor_employee_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employees.id"), nullable=True)
    assessed_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # certificate / assessment record / written appointment (FileBlob); required when Skill.requires_certificate
    evidence_file_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("file_blobs.id"), nullable=True)
    # SOP revision the assessment was made against (optional; 5.2 of the reverse-processing plan)
    sop_revision_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("sop_revisions.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active", index=True)
    notes: Mapped[Optional[str]] = mapped_column(String(1000))
    recorded_by: Mapped[Optional[str]] = mapped_column(String(100))   # the account that entered it
    revoked_by: Mapped[Optional[str]] = mapped_column(String(100))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    revoke_reason: Mapped[Optional[str]] = mapped_column(String(300))
    # the valid_until a 30-day expiry notice to HR was sent for (one notice per assessment and expiry date)
    expiry_notified_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class SkillRequirement(Base):
    __tablename__ = "skill_requirements"
    __table_args__ = (
        CheckConstraint("min_level BETWEEN 1 AND 3", name="ck_skill_requirement_level"),
        CheckConstraint("operation_type_id IS NOT NULL OR work_package_id IS NOT NULL", name="ck_skill_requirement_target"),
        UniqueConstraint("skill_id", "operation_type_id", "work_package_id", name="uq_skill_requirement"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    skill_id: Mapped[int] = mapped_column(Integer, ForeignKey("skills.id", ondelete="RESTRICT"), nullable=False, index=True)
    min_level: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    operation_type_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("operation_types.id"), nullable=True, index=True)
    work_package_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("work_packages.id", ondelete="CASCADE"), nullable=True, index=True)
    notes: Mapped[Optional[str]] = mapped_column(String(500))
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class SopRevision(Base):
    __tablename__ = "sop_revisions"
    __table_args__ = (
        UniqueConstraint("sop_id", "revision_no", name="uq_sop_revision_no"),
        CheckConstraint("change_class IN ('minor', 'major', 'safety')", name="ck_sop_revision_class"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sop_id: Mapped[int] = mapped_column(Integer, ForeignKey("sop_documents.id"), nullable=False, index=True)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    # the label acknowledgements carry (SopAck.version): the legacy free-text version for a backfilled first revision,
    # else the revision number
    version_label: Mapped[str] = mapped_column(String(20), nullable=False)
    sop_code: Mapped[str] = mapped_column(String(40), nullable=False)
    # snapshot of what readers see
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(30), nullable=False, default="process")
    language: Mapped[str] = mapped_column(String(5), nullable=False, default="zh")
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10))
    description: Mapped[Optional[str]] = mapped_column(Text)
    content: Mapped[Optional[str]] = mapped_column(Text)
    file_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("file_blobs.id"), nullable=True)
    media_json: Mapped[Optional[str]] = mapped_column(Text)   # [{id, file_id, step_key, caption, sha256}]
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    change_class: Mapped[str] = mapped_column(String(10), nullable=False, default="major")
    change_note: Mapped[Optional[str]] = mapped_column(String(500))
    published_by: Mapped[str] = mapped_column(String(100), nullable=False)
    published_at: Mapped[datetime] = mapped_column(nullable=False, default=lambda: datetime.utcnow())


class SopBinding(Base):
    __tablename__ = "sop_bindings"
    __table_args__ = (
        CheckConstraint("operation_type_id IS NOT NULL OR work_package_id IS NOT NULL", name="ck_sop_binding_target"),
        UniqueConstraint("sop_id", "work_package_id", "operation_type_id", name="uq_sop_binding"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sop_id: Mapped[int] = mapped_column(Integer, ForeignKey("sop_documents.id"), nullable=False, index=True)
    work_package_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("work_packages.id", ondelete="CASCADE"), nullable=True, index=True)
    operation_type_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("operation_types.id"), nullable=True, index=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class ImmutableRevisionError(RuntimeError):
    """A published SOP revision was about to be changed or deleted."""


@event.listens_for(SopRevision, "before_update")
def _revision_is_immutable(mapper, connection, target):  # noqa: ARG001
    raise ImmutableRevisionError("已发布的 SOP 版本不能修改：请编辑草稿并发布新版本")


@event.listens_for(SopRevision, "before_delete")
def _revision_is_not_deleted(mapper, connection, target):  # noqa: ARG001
    raise ImmutableRevisionError("已发布的 SOP 版本不能删除")
