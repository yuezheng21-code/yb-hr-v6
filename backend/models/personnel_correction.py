"""Only additive tables. A reversal never edits the original approval or its audit rows."""
from datetime import datetime
from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from backend.database import Base


class PersonnelSnapshot(Base):
    __tablename__ = "personnel_change_snapshots"
    __table_args__ = (UniqueConstraint("kind", "target_id"),)
    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False)
    kind = Column(String(16), nullable=False)
    target_id = Column(Integer, nullable=False)
    prior = Column(Text, nullable=False)
    applied = Column(Text, nullable=False)
    captured_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class PersonnelCorrection(Base):
    __tablename__ = "personnel_corrections"
    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    kind = Column(String(16), nullable=False)
    target_id = Column(Integer, nullable=False)
    # Unique while open. A completed reversal can't be applied to the same event twice.
    open_key = Column(String(64), unique=True)
    state = Column(String(16), nullable=False, index=True, default="pending")
    basis = Column(String(24), nullable=False)
    reason = Column(String(500), nullable=False)
    evidence = Column(String(160), nullable=False)
    effective_date = Column(Date, nullable=False)
    requested_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    replacement_id = Column(Integer, ForeignKey("file_blobs.id"))
    new_document_id = Column(Integer, ForeignKey("employee_documents.id"))
    preview = Column(Text, nullable=False)
    revision = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class CorrectionStep(Base):
    __tablename__ = "personnel_correction_steps"
    __table_args__ = (UniqueConstraint("case_id", "action"),)
    id = Column(Integer, primary_key=True)
    case_id = Column(Integer, ForeignKey("personnel_corrections.id"), nullable=False, index=True)
    action = Column(String(20), nullable=False)
    actor_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    actor = Column(String(100), nullable=False)
    note = Column(String(500), nullable=False)
    at = Column(DateTime, nullable=False, default=datetime.utcnow)
