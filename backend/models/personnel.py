"""
渊博579 HR V7 — 人事档案（Personalakte）

员工从录用到离职的全过程记录：
  FileBlob          上传/生成的文件内容（存数据库：Railway 容器无持久磁盘，重新部署不丢）
  EmployeeDocument  员工档案文件（证件、合同、补充协议、请假证明、Abmahnung…），只做软删除
  EmployeeContract  合同及其修订版本（parent_id 指向被修订的合同）
  LeaveRecord       请假
  EmployeeEvent     时间线：入职/合同/修订/调薪/绩效/警告/请假/离职/备注
  DocTemplate       合同与文书模板（{{占位符}}）
  SopDocument / SopAck  SOP 学习资料与学习确认
"""
from __future__ import annotations
from datetime import date, datetime
from typing import Optional
from sqlalchemy import String, Integer, Float, Boolean, Text, Date, ForeignKey, LargeBinary, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, deferred
from backend.database import Base


class FileBlob(Base):
    __tablename__ = "file_blobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # Optional object-storage key (S3 / Cloudflare R2). When set, bytes live in the bucket instead of PostgreSQL.
    storage_key: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # deferred: list queries never load file bytes; nullable when offloaded to object storage
    data: Mapped[Optional[bytes]] = deferred(mapped_column("data", LargeBinary, nullable=True))
    uploaded_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class EmployeeDocument(Base):
    __tablename__ = "employee_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    # id_doc / work_permit / contract / amendment / salary / performance / leave / warning /
    # termination / certificate / training / application / other
    category: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    file_id: Mapped[int] = mapped_column(Integer, ForeignKey("file_blobs.id"), nullable=False)
    source: Mapped[str] = mapped_column(String(20), default="upload")  # upload / generated
    template_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("doc_templates.id"), nullable=True)
    event_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employee_events.id"), nullable=True)
    approval_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("personnel_approvals.id"), nullable=True, index=True)
    valid_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)  # 证件/签证到期提醒
    notes: Mapped[Optional[str]] = mapped_column(Text)
    uploaded_by: Mapped[Optional[str]] = mapped_column(String(100))
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted_by: Mapped[Optional[str]] = mapped_column(String(100))
    deleted_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class EmployeeContract(Base):
    __tablename__ = "employee_contracts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    contract_no: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    parent_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employee_contracts.id"), nullable=True)
    # Arbeitgeber: the group company (GmbH) that is party to this contract. Every day under the contract belongs to it —
    # payroll, payslip letterhead, LODAS Mandant, intra-group leasing (contract_coverage.employer_on). Another employer is
    # a new employment relationship: a new contract, never an amendment. Employee.entity_id caches today's employer.
    employer_entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)
    # befristet / unbefristet / minijob / werkstudent / aushilfe / kurzfristig / ausbildung
    contract_type: Mapped[str] = mapped_column(String(20), default="befristet")
    position: Mapped[Optional[str]] = mapped_column(String(100))
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10))
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    probation_end: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    weekly_hours: Mapped[float] = mapped_column(Float, default=40.0)
    workdays_per_week: Mapped[int] = mapped_column(Integer, default=5)
    hourly_rate: Mapped[float] = mapped_column(Float, default=0.0)
    vacation_days: Mapped[int] = mapped_column(Integer, default=20)
    notice_period: Mapped[Optional[str]] = mapped_column(String(100))
    # draft / active / amended (superseded by a revision) / ended / cancelled (replaced before its start: never in force);
    # which days each version covers: services/contract_coverage.py
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    signed_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    change_summary: Mapped[Optional[str]] = mapped_column(Text)  # for amendments
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    # Berufsausbildung (contract_type "ausbildung", BBiG) — empty for every other contract type; checks in services/ausbildung.py
    training_occupation: Mapped[Optional[str]] = mapped_column(String(120))   # Ausbildungsberuf
    training_months: Mapped[Optional[int]] = mapped_column(Integer)           # 24 / 36 / 42 (Ausbildungsordnung)
    entry_year: Mapped[Optional[int]] = mapped_column(Integer)                # year training began → MAV table (§ 17 Abs. 2 BBiG)
    monthly_allowance: Mapped[Optional[float]] = mapped_column(Float)         # € gross / month of the current training year
    allowance_by_year: Mapped[Optional[str]] = mapped_column(Text)            # JSON, e.g. [724, 854, 977]
    school_days_per_week: Mapped[Optional[float]] = mapped_column(Float)      # Berufsschule
    ihk_registered_at: Mapped[Optional[date]] = mapped_column(Date)           # Eintragung beantragt (§ 36 BBiG)
    trainer_username: Mapped[Optional[str]] = mapped_column(String(50))       # Ausbilder/in (active account)
    trainer_aevo: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)  # Ausbildereignung (§ 30 BBiG, AEVO)
    training_plan_file_id: Mapped[Optional[int]] = mapped_column(Integer)     # betrieblicher Ausbildungsplan (file_blobs.id)
    report_checked_months: Mapped[Optional[str]] = mapped_column(Text)        # JSON ["2026-09", …]: Ausbildungsnachweis checked
    interim_exam_registered_at: Mapped[Optional[date]] = mapped_column(Date)  # Zwischenprüfung / Teil 1 angemeldet
    final_exam_registered_at: Mapped[Optional[date]] = mapped_column(Date)    # Abschlussprüfung angemeldet (§ 43 BBiG)
    health_exam_initial_at: Mapped[Optional[date]] = mapped_column(Date)      # Erstuntersuchung (§ 32 JArbSchG)
    health_exam_followup_at: Mapped[Optional[date]] = mapped_column(Date)     # erste Nachuntersuchung (§ 33 JArbSchG)
    # months of the same Berufsausbildung already done (employer change) or credited (§§ 7, 8 BBiG): the training year,
    # the step-ups and the minimum-allowance row count from the original start = start_date − credited_months
    credited_months: Mapped[Optional[int]] = mapped_column(Integer)
    # bound by a collective agreement: its allowance counts as adequate even below the statutory minimum (§ 17 Abs. 3 BBiG)
    tarif_bound: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)
    tariff_name: Mapped[Optional[str]] = mapped_column(String(120))
    # signed before it starts: the employee's pay model (allowance / back to hourly after the training) is switched by the
    # scheduled HR job on start_date (personnel.apply_due_contract_pay), not on signing
    pay_switch_pending: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)


class ShortTermYear(Base):
    """短期用工（kurzfristige Beschäftigung，§ 8 Abs. 1 Nr. 2 SGB IV）每人每年的申报：今年在其他雇主那里已做的
    短期用工天数（要合并计算），以及确认不是以此为生（nicht berufsmäßig）。"""
    __tablename__ = "short_term_years"
    __table_args__ = (UniqueConstraint("employee_id", "year", name="uq_short_term_year"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    prior_days: Mapped[int] = mapped_column(Integer, default=0)
    not_professional: Mapped[bool] = mapped_column(Boolean, default=False)
    status_note: Mapped[Optional[str]] = mapped_column(String(200))  # 例如 学生 / 退休 / 有主业
    declared_on: Mapped[Optional[date]] = mapped_column(Date)
    recorded_by: Mapped[Optional[str]] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class LeaveRecord(Base):
    __tablename__ = "leave_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    # urlaub / krank / kind_krank / unbezahlt / sonderurlaub / elternzeit / sonstiges
    leave_type: Mapped[str] = mapped_column(String(20), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    days: Mapped[float] = mapped_column(Float, default=0.0)  # working days
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending / approved / rejected
    certificate_required: Mapped[bool] = mapped_column(Boolean, default=False)  # AU-Bescheinigung
    notes: Mapped[Optional[str]] = mapped_column(Text)
    decided_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class EmployeeEvent(Base):
    __tablename__ = "employee_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    # hired / contract / amendment / salary / performance / warning / leave / termination / document / note
    event_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    event_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    details: Mapped[Optional[str]] = mapped_column(Text)  # JSON
    contract_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employee_contracts.id"), nullable=True)
    leave_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("leave_records.id"), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class PersonnelApproval(Base):
    """A requested personnel change. Its payload is only applied after approval."""
    __tablename__ = "personnel_approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    approval_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # leave / salary / termination
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    requested_by: Mapped[str] = mapped_column(String(100), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    decided_by: Mapped[Optional[str]] = mapped_column(String(100))
    decided_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    decision_note: Mapped[Optional[str]] = mapped_column(Text)
    approved_by: Mapped[Optional[str]] = mapped_column(String(100))
    approved_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    executed_by: Mapped[Optional[str]] = mapped_column(String(100))
    executed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    request_event_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employee_events.id"), nullable=True)
    event_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employee_events.id"), nullable=True)


class PersonnelApprovalAudit(Base):
    """Append-only audit entries for approval state transitions."""
    __tablename__ = "personnel_approval_audits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    approval_id: Mapped[int] = mapped_column(Integer, ForeignKey("personnel_approvals.id"), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)


class DocTemplate(Base):
    __tablename__ = "doc_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # contract / amendment / warning / termination / certificate / other — also the archive category
    category: Mapped[str] = mapped_column(String(30), nullable=False, default="other")
    language: Mapped[str] = mapped_column(String(5), default="de")
    description: Mapped[Optional[str]] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class SopDocument(Base):
    __tablename__ = "sop_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    # safety / process / quality / client / onboarding / other
    category: Mapped[str] = mapped_column(String(30), default="process", index=True)
    language: Mapped[str] = mapped_column(String(5), default="zh")
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10))  # 空 = 所有仓库
    description: Mapped[Optional[str]] = mapped_column(Text)
    content: Mapped[Optional[str]] = mapped_column(Text)  # inline text (optional)
    file_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("file_blobs.id"), nullable=True)
    version: Mapped[str] = mapped_column(String(20), default="1.0")  # label of the current published revision
    # short code frozen on jobs / work orders with the revision (e.g. SOP-RET-01); empty → "SOP-<id>"
    code: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    required: Mapped[bool] = mapped_column(Boolean, default=False)  # 必学
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class SopAck(Base):
    __tablename__ = "sop_acks"
    __table_args__ = (UniqueConstraint("sop_id", "user_id", "version", name="uq_sop_ack"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sop_id: Mapped[int] = mapped_column(Integer, ForeignKey("sop_documents.id"), nullable=False, index=True)
    # None: a paper acknowledgement of a worker without a system account (method "paper", recorded by a team leader);
    # PostgreSQL relaxes the old NOT NULL in database._migrate_schema
    user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    employee_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employees.id"), nullable=True)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    acked_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    # the immutable revision acknowledged (models.qualification.SopRevision); None = a legacy row of an older version
    revision_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("sop_revisions.id"), nullable=True, index=True)
    method: Mapped[Optional[str]] = mapped_column(String(10), default="self")   # self (own account) / paper (signed sheet)
    recorded_by: Mapped[Optional[str]] = mapped_column(String(100))            # who entered a paper acknowledgement
    evidence_file_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("file_blobs.id"), nullable=True)  # the signed sheet


class SopMedia(Base):
    """Image assets embedded in SOPs, optionally attached to a stable step key."""
    __tablename__ = "sop_media"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sop_id: Mapped[int] = mapped_column(Integer, ForeignKey("sop_documents.id"), nullable=False, index=True)
    file_id: Mapped[int] = mapped_column(Integer, ForeignKey("file_blobs.id"), nullable=False, index=True)
    step_key: Mapped[Optional[str]] = mapped_column(String(40), nullable=True, index=True)
    caption: Mapped[Optional[str]] = mapped_column(String(200))
    uploaded_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
