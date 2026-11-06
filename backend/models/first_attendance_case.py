"""Case storage only: no employment, payroll or account-state side effects."""
from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base


class FirstAttendanceCase(Base):
    __tablename__ = "first_attendance_cases"
    __table_args__ = (
        UniqueConstraint("employee_id", "contract_id", name="uq_first_attendance_contract"),
        CheckConstraint("version >= 1", name="ck_first_attendance_version"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="RESTRICT"), index=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("employee_contracts.id", ondelete="RESTRICT"), index=True)
    employer_id: Mapped[int] = mapped_column(ForeignKey("legal_entities.id", ondelete="RESTRICT"), index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[str] = mapped_column(Text, nullable=False)


class FirstAttendanceRevision(Base):
    __tablename__ = "first_attendance_revisions"
    __table_args__ = (
        UniqueConstraint("case_id", "version", name="uq_first_attendance_revision"),
        CheckConstraint("version >= 1", name="ck_first_attendance_revision_version"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("first_attendance_cases.id", ondelete="RESTRICT"), index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    snapshot: Mapped[str] = mapped_column(Text, nullable=False)
