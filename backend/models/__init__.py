from backend.models.user import User
from backend.models.first_attendance_case import FirstAttendanceCase, FirstAttendanceRevision  # noqa: F401
from backend.models.employee import Employee
from backend.models.supplier import Supplier
from backend.models.warehouse import Warehouse
from backend.models.timesheet import Timesheet
from backend.models.container import ContainerRecord
from backend.models.clock import ClockEvent
from backend.models.clock_correction_case import ClockCorrectionCase, ClockCorrectionCaseEvent
from backend.models.settlement import EmployeeSettlement, SupplierSettlement, ProjectSettlement
from backend.models.referral import ReferralRecord
from backend.models.commission import CommissionRecord, CommissionMonthly
from backend.models.quotation import Quotation, CostCalculation  # noqa: F401
from backend.models.dispatch import DispatchDemand, TalentPool  # noqa: F401
from backend.models.message import SystemMessage, MessageRead  # noqa: F401
from backend.models.relief import ReliefRequest, ReliefOffer  # noqa: F401
from backend.models.onboarding_docs import OnboardingCase, OnboardingItem, OnboardingEvent  # noqa: F401
from backend.models.agents import AgentItem, AgentEvent, AgentRun  # noqa: F401
from backend.models.integration import IntegrationConfig  # noqa: F401
from backend.models.audit_log import AuditLog  # noqa: F401
from backend.models.system_setting import SystemSetting  # noqa: F401
from backend.models.hr_management import (TalentSourceEvent, TalentDemandMatch, EmployeeOnboardingTask, EmployeeTrainingRecord, EmployeePPEIssue, PositionGrade, CompensationStructure, EmployeeCompensation, VacationBalanceAdjustment, TimeAccountEntry, AuegComplianceRule, MinimumWageRule, HRDataAccessLog, OvertimeMonthlyRule, MonthlyRewardPointAccrual, StatutoryStep, AssignmentNotice)  # noqa: F401
from backend.models.personnel import FileBlob, EmployeeDocument, EmployeeContract, LeaveRecord, EmployeeEvent, DocTemplate, SopDocument, SopAck, SopMedia, ShortTermYear  # noqa: F401
from backend.models.website import Lead  # noqa: F401
from backend.models.customer_project import CustomerProject, CustomerProjectEvent  # noqa: F401
from backend.models.finance import Payslip, Customer, Invoice, FinanceDocument, PayrollPeriod, ZeitkontoMonth  # noqa: F401
from backend.models.cash import CashBox, CashEntry, CashCount  # noqa: F401
from backend.models.compliance import ExternalAdvisor, ComplianceObligation, ComplianceEvent  # noqa: F401
from backend.models.group import LegalEntity  # noqa: F401
from backend.models.ui_translation import UiSource, UiTranslation  # noqa: F401
from backend.models.ticket import Ticket, TicketComment, TicketVote  # noqa: F401
from backend.models.mail import MailAccount, OutboundMail, PostalLetter  # noqa: F401
from backend.models.operation import OperationType, OperationLog, QualityEvent, OperatorAlias, IngestSource  # noqa: F401
from backend.models.verification import VerificationCase, VerificationAction  # noqa: F401
from backend.models.time_audit import TimeRecordAudit, TimeAuditAnchor, WorkTimeStatement  # noqa: F401
from backend.models.domain import CustomerWarehouseLink, CustomerContract, WorkPackage, WorkAssignment, StaffScopeAssignment, WorkPackageRate, WarehouseTask  # noqa: F401

__all__ = [
    "User", "Employee", "Supplier", "Warehouse",
    "Timesheet", "ContainerRecord", "ClockEvent",
    "EmployeeSettlement", "SupplierSettlement", "ProjectSettlement",
    "ReferralRecord", "CommissionRecord", "CommissionMonthly",
    "CustomerProject", "CustomerProjectEvent",
    "Quotation", "CostCalculation",
    "DispatchDemand", "TalentPool",
    "SystemMessage", "MessageRead",
    "IntegrationConfig",
    "AuditLog",
    "OperationType", "OperationLog", "QualityEvent", "OperatorAlias", "IngestSource",
    "VerificationCase", "VerificationAction", "TimeRecordAudit", "TimeAuditAnchor", "WorkTimeStatement",
    "CustomerWarehouseLink", "CustomerContract", "WorkPackage", "WorkAssignment",
    "StaffScopeAssignment", "WorkPackageRate", "WarehouseTask",
    "TalentSourceEvent", "TalentDemandMatch", "EmployeeOnboardingTask", "EmployeeTrainingRecord", "EmployeePPEIssue",
    "PositionGrade", "CompensationStructure", "EmployeeCompensation", "VacationBalanceAdjustment",
    "TimeAccountEntry", "AuegComplianceRule", "MinimumWageRule", "HRDataAccessLog", "OvertimeMonthlyRule", "MonthlyRewardPointAccrual",
]

from backend.models.management_reporting import ManagementReport, ManagementReportRecipient  # noqa: F401
from backend.models.executive import ExecutiveBriefing  # noqa: F401
from backend.models.relationship_management import (EntityEvaluation, EntityRestriction, CustomerContractTerms, CustomerWarehouseProfile, PartnerComplianceDocument)  # noqa: F401
__all__.extend(["ManagementReport", "ManagementReportRecipient", "ExecutiveBriefing", "EntityEvaluation", "EntityRestriction", "CustomerContractTerms", "CustomerWarehouseProfile", "PartnerComplianceDocument"])
from backend.models.work_job import LiveIssue, WorkJob, WorkJobMember, WorkSession  # noqa: F401
from backend.models.clock import ClockQrCode  # noqa: F401
from backend.models.wms_link import WmsInstance, WmsUserLink  # noqa: F401
from backend.models.ai_config import AiProviderConfig  # noqa: F401
from backend.models.mail import InboundMail  # noqa: F401
from backend.models.wms_kpi import WmsKpiDaily  # noqa: F401
from backend.models.admin_workspace import AdminManagedAsset, AdminWorkflowRequest, AdminWorkspaceItem  # noqa: F401,E402  (asset register / workflow tables: group.statement reads the assets, create_all must know them)
from backend.models.qualification import Skill, EmployeeSkill, SkillRequirement, SopRevision, SopBinding  # noqa: F401,E402  (P0-4 qualifications, P0-5 immutable SOP revisions)
from backend.models.wms_link import WmsOrderMapping  # noqa: F401,E402  (P0-8 工单映射 sent to the client-warehouse WMS with the downlink)
from backend.models.cost_model import CostParameterSet, OperationCostStandard  # noqa: F401,E402  (费用标准与毛利测算: cost parameters per entity + standard minutes per code, versioned)

from backend.models.automation import AutomationSubscription, AutomationFollowup, AutomationRun  # noqa: F401
from backend.models.org_structure import Department, DepartmentAssignment, Position, RoleChangeRequest  # noqa: F401,E402  (部门主数据, 兼任, 职位表, 角色确认)
from backend.models.management_review import ManagementReviewEvent  # noqa: F401

from backend.models.personnel_correction import PersonnelSnapshot, PersonnelCorrection, CorrectionStep  # noqa: F401
