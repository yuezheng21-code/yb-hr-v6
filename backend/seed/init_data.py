"""
渊博579 HR V7 — Seed Data
7 users + 8 suppliers + 10 warehouses

人员来源: desinn-warehouse-records skill (YUAN BO GmbH Arbeitszeitnachweis 工时单)
  - 周阳   : 小时工 (hourly), 579 业务线, Desinn仓主力
  - 志朋   : 供应商团队负责人, biz_line=579
  - Kamal  : 供应商团队负责人, biz_line=579 (剩余结算组)
  - 中国人组: 供应商团队, biz_line=渊博

仓库分组标记映射 (team_mark → supplier.code):
  "中"  / "中国" → SUP-006 (中国人组)
  "周"  / "阳"  / "周阳" → SUP-007 (周阳组)
  "周K" / "周L"           → SUP-007 (周阳子组, 归属周阳独立结算)
  "鹏"  / "志朋"           → SUP-003 (志朋组)
  ""   (无标记)            → SUP-005 (Kamal, 剩余结算)

Seeded login accounts are created only when their environment password is set.
No default passwords are embedded here. Existing account passwords are not reset unless the
one-time ADMIN_PASSWORD_RESET_ONCE flag is explicitly enabled for an admin rotation.

Environment variables:
  ADMIN_PASSWORD             Initial admin password; required to seed the admin login
  ADMIN_RECOVERY_EMAIL       Email address linked to the admin account for password recovery\n  ADMIN_PASSWORD_RESET_ONCE  Set to 1 for one deployment to rotate the existing admin password
  SEED_PASSWORD_HR           Optional initial password for the HR demo login
  SEED_PASSWORD_FINANCE      Optional initial password for the finance demo login
  SEED_PASSWORD_WH_UNA       Optional initial password for the warehouse demo login
  SEED_PASSWORD_SUP001       Optional initial password for the supplier demo login
  SEED_PASSWORD_MGR          Optional initial password for the manager demo login
  SEED_PASSWORD_ZHOUYANG     Optional initial password for the employee demo login
  SEED_PASSWORD_TEST_RUHR_EAST / SEED_PASSWORD_TEST_SUP003
                             Optional local/test demo login passwords
"""
from __future__ import annotations
import os
import hashlib
import json
from datetime import date, datetime
import bcrypt
from sqlalchemy.orm import Session
from sqlalchemy import select
from backend.models.user import User
from backend.models.supplier import Supplier
from backend.models.warehouse import Warehouse
from backend.models.employee import Employee
from backend.models.operation import OperationType
from backend.models.personnel import DocTemplate
from backend.models.hr_management import MinimumWageRule, PositionGrade
from backend.models.system_setting import SystemSetting
from backend.seed.templates import TEMPLATES

POSITION_GRADE_SEED = [
    {"code": "P1", "title": "新员工", "career_track": "物流现场", "level": 1, "competencies": "完成入职与安全培训；按岗位SOP作业"},
    {"code": "P2", "title": "熟练工", "career_track": "物流现场", "level": 2, "competencies": "岗位技能核验通过；出勤与质量达标"},
    {"code": "P3", "title": "高级熟练工", "career_track": "物流现场", "level": 3, "competencies": "可独立处理复杂工序并带教"},
    {"code": "P4", "title": "组长", "career_track": "一线管理", "level": 4, "competencies": "班组交接、出勤和安全管理核验通过"},
    {"code": "P5", "title": "高级组长", "career_track": "一线管理", "level": 5, "competencies": "可协调异常、替班和多岗位作业"},
    {"code": "P6", "title": "主管", "career_track": "现场管理", "level": 6, "competencies": "负责仓库KPI、工时核验与人员管理"},
    {"code": "P7", "title": "高级主管", "career_track": "现场管理", "level": 7, "competencies": "具备跨仓协调与持续改进能力"},
    {"code": "P8", "title": "区域经理", "career_track": "区域管理", "level": 8, "competencies": "区域成本、客户服务与合规管理"},
    {"code": "P9", "title": "运营负责人", "career_track": "经营管理", "level": 9, "competencies": "经营目标、组织能力和全区域风险管理"},
]

MINIMUM_WAGE_SEED = [
    {"scope": "DE_GENERAL", "hourly_rate": 12.82, "effective_from": date(2025, 1, 1), "effective_until": date(2025, 12, 31)},
    {"scope": "DE_GENERAL", "hourly_rate": 13.90, "effective_from": date(2026, 1, 1), "effective_until": date(2026, 12, 31)},
    {"scope": "DE_GENERAL", "hourly_rate": 14.60, "effective_from": date(2027, 1, 1), "effective_until": None},
    # 实施总计划 0.2: the AÜG wage floor (Lohnuntergrenze in der Arbeitnehmerüberlassung, § 3a AÜG). applies_to = aueg:
    # labor_law.minimum_wage_floor adds it for every day a person is employed by the group's agency company
    # (is_rental579_employee), whatever the work package of the day is.
    {"scope": "DE_AUEG_LPUG", "applies_to": "aueg", "hourly_rate": 15.33, "effective_from": date(2026, 9, 1),
     "effective_until": date(2027, 3, 31), "source_url": None, "verified_on": None,
     "notes": "派遣工资下限（§ 3a AÜG）：Rental 579 的派遣员工每天适用（派遣日、集团内借到承揽 / 服务包的日子、没有派遣的日子都算）。"
              "数额按实施总计划 0.2 登记，上线前请 HR 对照联邦公报里的条例原文核对并填写来源。"},
    {"scope": "DE_AUEG_LPUG", "applies_to": "aueg", "hourly_rate": 15.87, "effective_from": date(2027, 4, 1),
     "effective_until": date(2027, 9, 30), "source_url": None, "verified_on": None,
     "notes": "派遣工资下限（§ 3a AÜG）：Rental 579 的派遣员工每天适用（派遣日、集团内借到承揽 / 服务包的日子、没有派遣的日子都算）。"
              "数额按实施总计划 0.2 登记，上线前请 HR 对照联邦公报里的条例原文核对并填写来源。"},
]


def _hash(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


# Seed users are metadata only. An account is created only when its per-user
# bootstrap secret is explicitly supplied; startup never resets an existing password.
SEED_PASSWORD_ENV = {
    "admin": "ADMIN_PASSWORD",
    "hr": "SEED_PASSWORD_HR",
    "finance": "SEED_PASSWORD_FINANCE",
    "wh_una": "SEED_PASSWORD_WH_UNA",
    "sup001": "SEED_PASSWORD_SUP001",
    "mgr": "SEED_PASSWORD_MGR",
    "zhouyang": "SEED_PASSWORD_ZHOUYANG",
    "test_ruhr_east": "SEED_PASSWORD_TEST_RUHR_EAST",
    "test_sup003": "SEED_PASSWORD_TEST_SUP003",
    "qa_admin": "QA_PASSWORD_ADMIN",
    "qa_hr": "QA_PASSWORD_HR",
    "qa_finance": "QA_PASSWORD_FINANCE",
    "qa_warehouse": "QA_PASSWORD_WAREHOUSE",
    "qa_manager": "QA_PASSWORD_MANAGER",
    "qa_supplier": "QA_PASSWORD_SUPPLIER",
    "qa_employee": "QA_PASSWORD_EMPLOYEE",
    "qa_client": "QA_PASSWORD_CLIENT",
    "qa_supplier_2": "QA_PASSWORD_SUPPLIER_2",
    "test_warehouse_leader": "TEST_PASSWORD_WAREHOUSE_LEADER",
    "test_warehouse_manager": "TEST_PASSWORD_WAREHOUSE_MANAGER",
    "test_regional_manager": "TEST_PASSWORD_REGIONAL_MANAGER",
    "test_chairman": "TEST_PASSWORD_CHAIRMAN",
    "test_ceo": "TEST_PASSWORD_CEO",
    "test_operations_director": "TEST_PASSWORD_OPERATIONS_DIRECTOR",
    "test_hr_director": "TEST_PASSWORD_HR_DIRECTOR",
    "test_finance_director": "TEST_PASSWORD_FINANCE_DIRECTOR",
    "test_hr_assistant": "TEST_PASSWORD_HR_ASSISTANT",
    "test_finance_assistant": "TEST_PASSWORD_FINANCE_ASSISTANT",
    "test_admin_secretary": "TEST_PASSWORD_ADMIN_SECRETARY",
    "test_tech_support": "TEST_PASSWORD_TECH_SUPPORT",
    "test_worker": "TEST_PASSWORD_WORKER",
}

USERS = [
    {"username": "admin", "display_name": "系统管理员", "role": "admin"},
    {"username": "hr", "display_name": "HR王芳", "role": "hr"},
    {"username": "finance", "display_name": "财务李梅", "role": "fin"},
    {"username": "wh_una", "display_name": "UNA仓管李强", "role": "wh", "bound_warehouse": "UNA"},
    {"username": "sup001", "display_name": "德信负责人", "role": "sup"},
    {"username": "mgr", "display_name": "运营经理陈杰", "role": "mgr"},
    {"username": "zhouyang", "display_name": "周阳", "role": "worker", "account_category": "employee"},
    {"username": "test_ruhr_east", "display_name": "测试鲁尔东主管", "role": "mgr", "bound_zone": "鲁尔东"},
    {"username": "test_sup003", "display_name": "测试志朋供应商", "role": "sup", "bound_supplier_code": "SUP-003"},
    {"username": "qa_admin", "display_name": "TEST 管理员", "role": "admin"},
    {"username": "qa_hr", "display_name": "TEST 人事", "role": "hr"},
    {"username": "qa_finance", "display_name": "TEST 财务", "role": "fin"},
    {"username": "qa_warehouse", "display_name": "TEST 仓库终端", "role": "wh", "bound_warehouse": "QA1"},
    {"username": "qa_manager", "display_name": "TEST 运营经理", "role": "mgr", "bound_zone": "TEST"},
    {"username": "qa_supplier", "display_name": "TEST 供应商 A", "role": "sup", "bound_supplier_code": "QA-SUP-001"},
    {"username": "qa_supplier_2", "display_name": "TEST 供应商 B", "role": "sup", "bound_supplier_code": "QA-SUP-002"},
    {"username": "qa_employee", "display_name": "TEST 员工", "role": "worker", "account_category": "employee"},
    {"username": "qa_client", "display_name": "TEST 客户", "role": "client", "account_category": "client", "client_warehouses": "QA1,QA2,QA3"},
    # Role-based QA accounts are real login users, each linked below to its HR employee record.
    {"username": "test_warehouse_leader", "display_name": "TEST 驻仓组长", "role": "team_leader", "account_category": "employee", "bound_warehouse": "QA1"},
    {"username": "test_warehouse_manager", "display_name": "TEST 驻仓经理", "role": "warehouse_manager", "account_category": "employee", "bound_warehouse": "QA1"},
    {"username": "test_regional_manager", "display_name": "TEST 区域经理", "role": "regional_manager", "account_category": "employee", "bound_zone": "TEST-鲁尔东"},
    {"username": "test_chairman", "display_name": "TEST 董事长", "role": "chair", "account_category": "employee"},
    {"username": "test_ceo", "display_name": "TEST CEO", "role": "ceo", "account_category": "employee"},
    {"username": "test_operations_director", "display_name": "TEST 运营总监", "role": "operations_director", "account_category": "employee"},
    {"username": "test_hr_director", "display_name": "TEST 人事总监", "role": "hr", "account_category": "employee"},
    {"username": "test_finance_director", "display_name": "TEST 财务总监", "role": "fin", "account_category": "employee"},
    {"username": "test_hr_assistant", "display_name": "TEST 人事助理", "role": "hr", "account_category": "employee"},
    {"username": "test_finance_assistant", "display_name": "TEST 财务助理", "role": "fin", "account_category": "employee"},
    {"username": "test_admin_secretary", "display_name": "TEST 行政秘书", "role": "worker", "account_category": "employee"},
    {"username": "test_tech_support", "display_name": "TEST 技术支持", "role": "worker", "account_category": "employee"},
    {"username": "test_worker", "display_name": "TEST 工人", "role": "worker", "account_category": "employee"},
]

def _seed_password(username: str) -> str | None:
    env_name = SEED_PASSWORD_ENV.get(username)
    password = os.environ.get(env_name, "").strip() if env_name else ""
    return password or None

SUPPLIERS = [
    # ── 原有供应商 ────────────────────────────────────────────────────────────
    {"code": "SUP-001", "name": "德信人力",   "supplier_type": "labor", "biz_line": "渊博",
     "contact_person": "张总",  "phone": "+49-201-111111", "status": "active", "rating": "A"},
    {"code": "SUP-002", "name": "Yaro团队",  "supplier_type": "labor", "biz_line": "579",
     "contact_person": "Yaro",  "phone": "+49-201-222222", "status": "active", "rating": "B"},
    {"code": "SUP-003", "name": "志朋组",    "supplier_type": "labor", "biz_line": "579",
     "contact_person": "志朋",  "phone": "+49-201-303030", "status": "active", "rating": "B",
     "notes": "工时单标记: 鹏 / 志朋 → 本组。独立柜数结算。"},
    {"code": "SUP-004", "name": "Bobi团队", "supplier_type": "labor", "biz_line": "渊博",
     "contact_person": "Bobi",  "phone": "+49-201-444444", "status": "active", "rating": "C"},
    {"code": "SUP-005", "name": "Kamal分支", "supplier_type": "mixed", "biz_line": "579",
     "contact_person": "Kamal", "phone": "+49-201-555555", "status": "active", "rating": "B",
     "notes": "工时单剩余结算组: 无分组标记的柜全归本组。结算公式: Kamal = 主表总折算 − 各标记组合计。"},
    # ── 新增供应商 (来源: desinn-warehouse-records skill 工时单分组规则) ────────
    {"code": "SUP-006", "name": "中国人组",  "supplier_type": "labor", "biz_line": "渊博",
     "contact_person": "中国人组负责人", "phone": "", "status": "active", "rating": "B",
     "notes": "工时单标记: 中 / 中国 → 本组。"},
    {"code": "SUP-007", "name": "周阳组",   "supplier_type": "labor", "biz_line": "579",
     "contact_person": "周阳",  "phone": "+49-201-700700", "status": "active", "rating": "A",
     "notes": "工时单标记: 周 / 阳 / 周阳 → 本组。子分组 周K / 周L 归属本组独立结算。"},
    {"code": "SUP-008", "name": "Oldi团队", "supplier_type": "labor", "biz_line": "579",
     "contact_person": "Oldi",  "phone": "+49-201-333333", "status": "active", "rating": "B"},
    {"code": "QA-SUP-001", "name": "TEST QA 供应商", "supplier_type": "labor", "biz_line": "QA",
     "contact_person": "TEST", "phone": "", "status": "active", "rating": "B", "notes": "仅用于功能测试"},
    {"code": "QA-SUP-002", "name": "TEST QA 供应商 B", "supplier_type": "labor", "biz_line": "QA", "contact_person": "TEST B", "phone": "", "status": "active", "rating": "B", "notes": "仅用于供应商隔离测试"},
]

WAREHOUSES = [
    # ── 鲁尔东 ────────────────────────────────────────────────────────────────
    {"code": "UNA", "name": "UNA仓 (Unna)",
     "zone": "鲁尔东", "biz_line": "渊博",
     "rate_hourly": 17.50, "rate_load_20gp": 90.0,  "rate_unload_20gp": 80.0,
     "rate_load_40gp": 130.0, "rate_unload_40gp": 120.0, "rate_45hc": 150.0},
    {"code": "DHL", "name": "DHL仓 (Dortmund)",
     "zone": "鲁尔东", "biz_line": "渊博",
     "rate_hourly": 18.00, "rate_load_20gp": 90.0,  "rate_unload_20gp": 80.0,
     "rate_load_40gp": 130.0, "rate_unload_40gp": 120.0, "rate_45hc": 150.0},
    {"code": "BOC", "name": "BOC仓 (Bochum)",
     "zone": "鲁尔东", "biz_line": "579",
     "rate_hourly": 17.00, "rate_load_20gp": 85.0,  "rate_unload_20gp": 75.0,
     "rate_load_40gp": 125.0, "rate_unload_40gp": 115.0, "rate_45hc": 145.0},
    # ── 鲁尔西 ────────────────────────────────────────────────────────────────
    {"code": "BGK", "name": "BGK仓 (Bottrop)",
     "zone": "鲁尔西", "biz_line": "渊博",
     "rate_hourly": 17.50, "rate_load_20gp": 85.0,  "rate_unload_20gp": 75.0,
     "rate_load_40gp": 125.0, "rate_unload_40gp": 115.0, "rate_45hc": 145.0},
    {"code": "ESN", "name": "ESN仓 (Essen)",
     "zone": "鲁尔西", "biz_line": "渊博",
     "rate_hourly": 17.50, "rate_load_20gp": 85.0,  "rate_unload_20gp": 75.0,
     "rate_load_40gp": 125.0, "rate_unload_40gp": 115.0, "rate_45hc": 145.0},
    {"code": "DBG", "name": "DBG仓 (Duisburg)",
     "zone": "鲁尔西", "biz_line": "579",
     "rate_hourly": 17.00, "rate_load_20gp": 85.0,  "rate_unload_20gp": 75.0,
     "rate_load_40gp": 125.0, "rate_unload_40gp": 115.0, "rate_45hc": 145.0},
    {"code": "DUS", "name": "DUS仓 (Düsseldorf)",
     "zone": "鲁尔西", "biz_line": "渊博",
     "rate_hourly": 18.50, "rate_load_20gp": 95.0,  "rate_unload_20gp": 85.0,
     "rate_load_40gp": 135.0, "rate_unload_40gp": 125.0, "rate_45hc": 160.0},
    # ── 南部 ──────────────────────────────────────────────────────────────────
    {"code": "KLN", "name": "KLN仓 (Köln)",
     "zone": "南部", "biz_line": "渊博",
     "rate_hourly": 18.00, "rate_load_20gp": 90.0,  "rate_unload_20gp": 80.0,
     "rate_load_40gp": 130.0, "rate_unload_40gp": 120.0, "rate_45hc": 155.0},
    {"code": "WPT", "name": "WPT仓 (Wuppertal)",
     "zone": "南部", "biz_line": "579",
     "rate_hourly": 17.00, "rate_load_20gp": 82.0,  "rate_unload_20gp": 72.0,
     "rate_load_40gp": 122.0, "rate_unload_40gp": 112.0, "rate_45hc": 142.0},
    {"code": "MGL", "name": "MGL仓 (Mönchengladbach)",
     "zone": "南部", "biz_line": "579",
     "rate_hourly": 17.00, "rate_load_20gp": 82.0,  "rate_unload_20gp": 72.0,
     "rate_load_40gp": 122.0, "rate_unload_40gp": 112.0, "rate_45hc": 142.0},
    {"code": "QA1", "name": "TEST QA 仓 Essen", "zone": "TEST-鲁尔东", "address": "TEST 45127 Essen", "latitude": 51.4556, "longitude": 7.0116, "biz_line": "QA",
     "rate_hourly": 17.50, "rate_load_20gp": 85.0, "rate_unload_20gp": 75.0,
     "rate_load_40gp": 125.0, "rate_unload_40gp": 115.0, "rate_45hc": 145.0},
    {"code": "QA2", "name": "TEST QA 仓 Duisburg", "zone": "TEST-鲁尔西", "address": "TEST 47051 Duisburg", "latitude": 51.4344, "longitude": 6.7623, "biz_line": "QA",
     "rate_hourly": 18.00, "rate_load_20gp": 90.0, "rate_unload_20gp": 80.0,
     "rate_load_40gp": 130.0, "rate_unload_40gp": 120.0, "rate_45hc": 150.0},
    {"code": "QA3", "name": "TEST QA 仓 Köln", "zone": "TEST-南部", "address": "TEST 50667 Köln", "latitude": 50.9375, "longitude": 6.9603, "biz_line": "QA",
     "rate_hourly": 19.00, "rate_load_20gp": 95.0, "rate_unload_20gp": 85.0,
     "rate_load_40gp": 135.0, "rate_unload_40gp": 125.0, "rate_45hc": 155.0},
]

# ── 员工种子 (来源: 工时单 hourly_workers + daily_attendance) ─────────────────
# 仅包含在 YUAN BO GmbH Arbeitszeitnachweis 中有 Start/End/Total 记录的小时工
# 其他日常到岗工人由 HR 在系统中手动录入
EMPLOYEES = [
    {
        "emp_no": "EMP-ZY-001",
        "name": "周阳",
        "source_type": "own",           # 渊博自有员工
        "biz_line": "579",
        "settlement_type": "hourly",
        "grade": "P2",
        "primary_warehouse": "DBG",     # 主仓: Duisburg (工时单最常出现)
        "position": "仓库主管",
        "languages": "zh",
        "status": "active",
        "notes": (
            "小时工, 每日单独记录 Start/End/Pause/Total。"
            "工时单标记 '周'/'阳'/'周阳' 均指本人所带团队(周阳组, SUP-007)。"
            "周K/周L 为其招募的子组, 独立结算但归属周阳管理。"
        ),
    },
    {"emp_no": "TEST-UNA-001", "name": "测试自有 UNA", "source_type": "own", "biz_line": "渊博",
     "settlement_type": "hourly", "grade": "P1", "primary_warehouse": "UNA", "position": "仓库工", "hourly_rate": 17.5, "status": "active"},
    {"emp_no": "TEST-BOC-001", "name": "测试志朋 BOC", "source_type": "supplier", "supplier_code": "SUP-003", "biz_line": "579",
     "settlement_type": "hourly", "grade": "P3", "primary_warehouse": "BOC", "position": "组长", "hourly_rate": 18, "status": "active"},
    {"emp_no": "TEST-QA-001", "name": "TEST QA 员工", "source_type": "own", "biz_line": "QA",
     "settlement_type": "hourly", "grade": "P2", "primary_warehouse": "QA1", "position": "TEST 操作员",
     "hourly_rate": 17.50, "status": "active"},
    {"emp_no": "TEST-QA-SUP-001", "name": "TEST QA 供应商 A 员工", "source_type": "supplier", "supplier_code": "QA-SUP-001", "biz_line": "QA", "settlement_type": "hourly", "grade": "P2", "primary_warehouse": "QA1", "position": "TEST 供应商作业员", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-SUP-002", "name": "TEST QA 供应商 B 员工", "source_type": "supplier", "supplier_code": "QA-SUP-002", "biz_line": "QA", "settlement_type": "hourly", "grade": "P2", "primary_warehouse": "QA3", "position": "TEST 供应商作业员", "hourly_rate": 19.00, "status": "active"},
    {"emp_no": "TEST-QA-002", "name": "TEST QA 自有员工 B", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P1", "primary_warehouse": "QA2", "position": "TEST 仓库工", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-003", "name": "TEST QA 自有员工 C", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P2", "primary_warehouse": "QA3", "position": "TEST 组长", "hourly_rate": 19.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-01", "name": "TEST 组长", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P4", "primary_warehouse": "QA1", "position": "驻仓组长", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-02", "name": "TEST 经理", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P6", "primary_warehouse": "QA1", "position": "驻仓经理", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-03", "name": "TEST 区域", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P8", "primary_warehouse": "QA1", "position": "区域经理", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-04", "name": "TEST 董事长", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P9", "primary_warehouse": "QA1", "position": "董事长", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-05", "name": "TEST CEO", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P9", "primary_warehouse": "QA1", "position": "CEO", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-06", "name": "TEST 运营", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P9", "primary_warehouse": "QA1", "position": "运营总监", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-07", "name": "TEST 人事总监", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P9", "primary_warehouse": "QA1", "position": "人事总监", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-08", "name": "TEST 财务总监", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P9", "primary_warehouse": "QA1", "position": "财务总监", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-09", "name": "TEST 人事助理", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P3", "primary_warehouse": "QA1", "position": "人事助理", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-10", "name": "TEST 财务助理", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P3", "primary_warehouse": "QA1", "position": "财务助理", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-11", "name": "TEST 行政秘书", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P3", "primary_warehouse": "QA1", "position": "行政秘书", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-12", "name": "TEST 技术支持", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P3", "primary_warehouse": "QA1", "position": "技术支持", "hourly_rate": 18.00, "status": "active"},
    {"emp_no": "TEST-QA-ROLE-13", "name": "TEST 工人", "source_type": "own", "biz_line": "QA", "settlement_type": "hourly", "grade": "P1", "primary_warehouse": "QA1", "position": "仓库工", "hourly_rate": 18.00, "status": "active"},
]

# ── 分组标记→供应商代码 参考表 (供前端/结算模块使用) ────────────────────────────
# 同步自 desinn-warehouse-records skill 的 team_mapping
TEAM_MARK_TO_SUPPLIER = {
    "中":   "SUP-006",   # 中国人组
    "中国": "SUP-006",
    "周":   "SUP-007",   # 周阳组
    "阳":   "SUP-007",
    "周阳": "SUP-007",
    "周K":  "SUP-007",   # 周阳子组
    "周L":  "SUP-007",
    "鹏":   "SUP-003",   # 志朋组
    "志朋": "SUP-003",
    "":     "SUP-005",   # Kamal (剩余)
}


# ── 作业类型 (工效标准) ───────────────────────────────────────────────────────
# standard_uph = 每人每小时标准产量；以下为行业经验起始值，请按各仓实测（时间研究）调整。
# 卸/装柜的单位为「柜」，标准 UPH 为 柜/人时（例如 20GP 4人约 1.7h 完成 ≈ 0.15）。
OPERATION_TYPES = [
    {"code": "RECV",  "name": "收货/入库",   "name_de": "Wareneingang",     "category": "inbound",   "unit": "件", "standard_uph": 250,
     "keywords": "收货,入库,到货,inbound,receiv,wareneingang"},
    {"code": "PUT",   "name": "上架",        "name_de": "Einlagerung",      "category": "putaway",   "unit": "件", "standard_uph": 200,
     "keywords": "上架,putaway,einlager"},
    {"code": "PICK",  "name": "拣货",        "name_de": "Kommissionierung", "category": "picking",   "unit": "件", "standard_uph": 120,
     "keywords": "拣货,配货,拣选,pick,kommission"},
    {"code": "PACK",  "name": "打包/复核",   "name_de": "Verpackung",       "category": "packing",   "unit": "件", "standard_uph": 80,
     "keywords": "打包,包装,复核,称重,pack,verpack"},
    {"code": "LABEL", "name": "贴标/换标",   "name_de": "Etikettierung",    "category": "labeling",  "unit": "件", "standard_uph": 300,
     "keywords": "贴标,换标,label,etikett"},
    {"code": "OUT",   "name": "出库/装车交接", "name_de": "Warenausgang",    "category": "outbound",  "unit": "箱", "standard_uph": 60,
     "keywords": "出库,发货,交接,outbound,ship,warenausgang"},
    {"code": "RET",   "name": "退货处理",    "name_de": "Retourenbearbeitung", "category": "returns", "unit": "件", "standard_uph": 60,
     "keywords": "退货,退件,return,retour"},
    {"code": "INV",   "name": "盘点",        "name_de": "Inventur",         "category": "inventory", "unit": "件", "standard_uph": 400,
     "keywords": "盘点,inventur,inventory,count"},
    {"code": "AMZ_FBA", "name": "Amazon FBA 备货(贴FNSKU/装箱)", "name_de": "FBA-Vorbereitung", "category": "labeling",
     "unit": "件", "client": "Amazon", "standard_uph": 150, "keywords": "fba,fnsku,备货"},
    {"code": "TEMU_SORT", "name": "TEMU 分拣打包", "name_de": "TEMU Sortierung", "category": "packing",
     "unit": "件", "client": "TEMU", "standard_uph": 150, "keywords": "temu,分拣"},
    {"code": "CNT_U20",  "name": "卸柜 20GP", "name_de": "Entladung 20'",  "category": "container", "unit": "柜", "standard_uph": 0.15},
    {"code": "CNT_U40",  "name": "卸柜 40GP/HC", "name_de": "Entladung 40'", "category": "container", "unit": "柜", "standard_uph": 0.08},
    {"code": "CNT_U45",  "name": "卸柜 45HC", "name_de": "Entladung 45'",  "category": "container", "unit": "柜", "standard_uph": 0.07},
    {"code": "CNT_ULKW", "name": "卸货 LKW",  "name_de": "Entladung LKW",  "category": "container", "unit": "柜", "standard_uph": 0.25},
    {"code": "CNT_L20",  "name": "装柜 20GP", "name_de": "Beladung 20'",   "category": "container", "unit": "柜", "standard_uph": 0.15},
    {"code": "CNT_L40",  "name": "装柜 40GP/HC", "name_de": "Beladung 40'", "category": "container", "unit": "柜", "standard_uph": 0.08},
    {"code": "CNT_L45",  "name": "装柜 45HC", "name_de": "Beladung 45'",   "category": "container", "unit": "柜", "standard_uph": 0.07},
    {"code": "CNT_LLKW", "name": "装货 LKW",  "name_de": "Beladung LKW",   "category": "container", "unit": "柜", "standard_uph": 0.25},
    {"code": "PROJ",  "name": "项目作业(计时)", "name_de": "Projektarbeit", "category": "project", "unit": "小时", "standard_uph": 0,
     "keywords": "项目,project,projekt"},
    # ── Codes our WMS sends (docs/WMS作业中枢与仓库方系统对接方案.md 6.2 #12, P0-6). Matched by exact code only (no
    # keywords: they must never capture file imports of other systems); rates 0 until HR / finance set them.
    # Job types (/work-jobs/ingest op_code): the dispatch gate checks the skill requirements set on them.
    {"code": "WMS_RECEIVE",   "name": "收货（WMS 任务）",     "name_de": "Wareneingang (WMS)",      "category": "inbound",   "unit": "件"},
    {"code": "WMS_UNLOAD",    "name": "卸柜收货（WMS 任务）", "name_de": "Containerentladung (WMS)", "category": "inbound",   "unit": "件"},
    {"code": "WMS_TRANSLOAD", "name": "快拆卸柜（WMS 任务）", "name_de": "Transload (WMS)",          "category": "container", "unit": "托"},
    {"code": "WMS_PICK",      "name": "波次拣货（WMS 任务）", "name_de": "Wellenkommissionierung (WMS)", "category": "picking", "unit": "件"},
    {"code": "WMS_RETURN",    "name": "退货收货 / 鉴定（WMS 任务）", "name_de": "Retourenprüfung (WMS)", "category": "returns", "unit": "件"},
    {"code": "WMS_VAS",       "name": "增值服务（WMS 任务）", "name_de": "Value-Added-Service (WMS)", "category": "other",    "unit": "件"},
    {"code": "WMS_TASK",      "name": "仓内作业指令（WMS 任务）", "name_de": "Lagerauftrag (WMS)",   "category": "other",     "unit": "件"},
    # Work events of a value-added service (/ops/ingest op = vas_<service>, one per completion with the real quantity,
    # 6.2 #11). Relabel (vas_relabel) stays on LABEL, now through the WMS action map (ops_ingest.WMS_ACTION_CODES).
    {"code": "VAS_KITTING",    "name": "组套",     "name_de": "Kitting",          "category": "other",   "unit": "套"},
    {"code": "VAS_DEKITTING",  "name": "拆套",     "name_de": "De-Kitting",       "category": "other",   "unit": "套"},
    {"code": "VAS_PHOTO",      "name": "拍照（增值）", "name_de": "Fotoservice",  "category": "other",   "unit": "件"},
    {"code": "VAS_INSPECTION", "name": "质检（增值）", "name_de": "Qualitätsprüfung", "category": "other", "unit": "件"},
    {"code": "VAS_REPACK",     "name": "重新包装", "name_de": "Umverpackung",     "category": "packing", "unit": "件"},
    # ── Returns / after-sales repair (docs/逆向处理与售后维修专项方案.md 4.0 / 4.1 / 8.2 H3). One code = fee code = HR
    # operation code = WorkPackageRate.operation_code. Prices 0 (finance fills them per work package); standard_uph from the
    # default standard minutes (cost model, C3); safety steps (REP_SAFETY, BATT) carry no efficiency target (方案 5.5:
    # safety tests are never paced). Matched by the WMS action map (ret_* events), exact code or exact name; no keywords —
    # except RELABEL's 'relabel' / 'umetikett', so a relabel text no longer lands on LABEL through 'label'. Names differ
    # from the existing ones (换标 → LABEL, 重新包装 → VAS_REPACK keep matching as before). Repair depth: module swap
    # only (R05a test / triage, no component-level repair, no R05b fault diagnosis).
    # Per-customer variants are NOT seeded: REP_TEST_<品类> (test tier per product category, e.g. REP_TEST_PHONE) and
    # REP_FLAT_<类别> (flat repair price per repair class, e.g. REP_FLAT_SCREEN) are added by HR in 作业记录 › 作业类型 with
    # that exact code when a customer contract has such tiers, then priced on the work package.
    {"code": "RET_RECEIPT",   "name": "退货收货登记（按包裹）", "name_de": "Retoureneingang (Erfassung je Paket)", "category": "returns", "unit": "单", "standard_uph": 40},
    {"code": "RET_UNKNOWN",   "name": "无主件处理",       "name_de": "Klärung unbekannter Retouren",  "category": "returns", "unit": "件", "standard_uph": 10},
    {"code": "RET_INSPECT",   "name": "退货初检",         "name_de": "Retouren-Erstprüfung",          "category": "returns", "unit": "件", "standard_uph": 20},
    {"code": "RET_GRADE",     "name": "退货分级",         "name_de": "Retouren-Klassifizierung (Grading)", "category": "returns", "unit": "件", "standard_uph": 30},
    {"code": "RET_PHOTO",     "name": "退货标准照片组",   "name_de": "Retouren-Fotoset",              "category": "returns", "unit": "件", "standard_uph": 40},
    {"code": "RET_VIDEO",     "name": "开箱视频",         "name_de": "Auspackvideo",                  "category": "returns", "unit": "件", "standard_uph": 20},
    {"code": "REP_TEST",      "name": "功能测试 / 分流（R05a）", "name_de": "Funktionstest / Triage (R05a)", "category": "other", "unit": "件", "standard_uph": 5},
    {"code": "REP_DIAG",      "name": "诊断费（R05a 范围）", "name_de": "Diagnosepauschale (Umfang R05a)", "category": "other", "unit": "件", "standard_uph": 3},
    {"code": "REP_LABOR",     "name": "维修工时（换模块，15 分钟计）", "name_de": "Reparaturzeit Modultausch (15-Minuten-Takt)", "category": "other", "unit": "小时"},
    {"code": "REP_PARTS",     "name": "备件（采购价加成）", "name_de": "Ersatzteile (Einkaufspreis + Handling)", "category": "other", "unit": "件"},
    {"code": "REP_SAFETY",    "name": "维修后电气安全测试（VDE 0701）", "name_de": "Sicherheitsprüfung nach Reparatur (VDE 0701)", "category": "other", "unit": "件"},
    {"code": "DATA_WIPE",     "name": "数据擦除 + 证书",  "name_de": "Datenlöschung mit Zertifikat",  "category": "other", "unit": "件", "standard_uph": 10},
    {"code": "MEDIA_DESTROY", "name": "存储介质物理销毁", "name_de": "Physische Datenträgervernichtung", "category": "other", "unit": "件", "standard_uph": 20},
    {"code": "RELABEL",       "name": "退货换标",         "name_de": "Umetikettierung (Retoure)",     "category": "labeling", "unit": "件", "standard_uph": 120,
     "keywords": "relabel,umetikett"},
    {"code": "REPACK",        "name": "退货重新包装",     "name_de": "Neuverpackung (Retoure)",       "category": "packing", "unit": "件", "standard_uph": 20},
    {"code": "CLEAN",         "name": "清洁 / 外观翻新",  "name_de": "Reinigung / optische Aufbereitung", "category": "returns", "unit": "件", "standard_uph": 10},
    {"code": "RTV",           "name": "退回供应商处理",   "name_de": "Rücksendung an Lieferanten (RTV)", "category": "returns", "unit": "单", "standard_uph": 7.5},
    {"code": "LIQ_PREP",      "name": "清货批次准备",     "name_de": "Vorbereitung Restpostenverkauf", "category": "returns", "unit": "托", "standard_uph": 3},
    {"code": "DESTROY",       "name": "销毁处理（经审批）", "name_de": "Vernichtung (freigegeben)",   "category": "returns", "unit": "件", "standard_uph": 30},
    {"code": "BATT",          "name": "锂电池隔离 / 危险品包装", "name_de": "Lithiumbatterie: Quarantäne / Gefahrgutverpackung", "category": "returns", "unit": "件"},
    {"code": "STORE_RET",     "name": "退货区存储（托·天）", "name_de": "Retourenlagerung (Palette × Tag)", "category": "returns", "unit": "托"},
]


def seed_operation_types(db: Session) -> int:
    """Create the default operation types (incl. the WMS codes) once, by code; an existing row — HR's edits of rates,
    names, keywords — is never overwritten. Returns how many were added.

    The ids of the rows it inserts for the returns codes are kept in system setting RETURNS_SEED_KEY (JSON list): only
    those rows are new to customer files (ops_ingest.Matcher); a type HR had created with such a code before is not.
    A database the returns seed ran on before that record existed gets it derived once (derive_returns_seed_ids). Ids
    whose row is gone are dropped. Concurrent startups: the first one holds the record, the other one skips."""
    from sqlalchemy.exc import IntegrityError
    from backend.services.ops_ingest import RETURNS_CODES, RETURNS_SEED_KEY, derive_returns_seed_ids

    marker = db.scalar(select(SystemSetting).where(SystemSetting.key == RETURNS_SEED_KEY).with_for_update())
    first = marker is None
    if first:
        try:
            with db.begin_nested():
                marker = SystemSetting(key=RETURNS_SEED_KEY, value="[]", updated_by="系统")
                db.add(marker)
                db.flush()
        except IntegrityError:
            return 0   # another process is seeding right now
    try:
        seeded = {int(i) for i in json.loads(marker.value or "[]")}
    except (TypeError, ValueError):
        seeded, first = set(), True
    inserted = []
    for t in OPERATION_TYPES:
        if db.scalar(select(OperationType).where(OperationType.code == t["code"])) is None:
            row = OperationType(**t)
            db.add(row)
            inserted.append(row)
    db.flush()
    seeded |= {row.id for row in inserted if row.code in RETURNS_CODES}
    if first:   # after this run's rows: they are part of the creation times the seed date is read from
        seeded |= derive_returns_seed_ids(db, OPERATION_TYPES)
    if seeded:
        seeded = set(db.scalars(select(OperationType.id).where(OperationType.id.in_(seeded),
                                                               OperationType.code.in_(RETURNS_CODES))).all())
    value = json.dumps(sorted(seeded))
    if marker.value != value:
        marker.value = value
        marker.updated_by = "系统"
    db.flush()
    return len(inserted)


def _is_fallback_login(account, emp) -> bool:
    """The login the seed made for an employee without one (_create_employee_account without a name): employee_{id}
    before 2026-11-04, now the name in plain letters (+ a number when taken) or emp{id} (services/login_id)."""
    import re
    from backend.services.login_id import from_name
    name = account.username or ""
    if name in (f"employee_{emp.id}", f"emp{emp.id}"):
        return True
    base = from_name(emp.name)
    return account.role == "worker" and len(base) >= 3 and re.fullmatch(re.escape(base) + r"\d*", name) is not None


def run_seed(db: Session) -> None:
    from backend.services.clean_start import demo_seed_enabled
    demo = demo_seed_enabled(db)   # off for good once the test data was purged (clean start): admin + reference data only
    # ── Users ────────────────────────────────────────────────────────────────
    for u in USERS:
        if not demo and u["username"] != "admin":
            continue
        initial_password = _seed_password(u["username"])
        existing = db.scalar(select(User).where(User.username == u["username"]))
        if existing is None:
            if not initial_password:
                continue
            user = User(
                username=u["username"],
                password_hash=_hash(initial_password),
                display_name=u["display_name"],
                email=(os.environ.get("ADMIN_RECOVERY_EMAIL", "").strip().lower() or None) if u["username"] == "admin" else None,
                role=u["role"],
                account_category=u.get("account_category", "non_employee"),
                bound_warehouse=u.get("bound_warehouse"),
                bound_zone=u.get("bound_zone"),
                client_warehouses=u.get("client_warehouses"),
                permissions=json.dumps(u["permissions"]) if u.get("permissions") is not None else None,
            )
            db.add(user)
        else:
            if u["username"] == "admin":
                recovery_email = os.environ.get("ADMIN_RECOVERY_EMAIL", "").strip().lower()
                if recovery_email:
                    existing.email = recovery_email
            # An explicit, temporary password rotation flag allows a one-time admin password rotation.
            # Turn the flag back off and redeploy immediately after the rotation.
            if u["username"] == "admin" and initial_password and os.environ.get("ADMIN_PASSWORD_RESET_ONCE") == "1":
                # Rotate once per distinct ADMIN_PASSWORD value: a later password reset by the admin is not
                # silently undone on the next restart while the flag is still set.
                marker = hashlib.sha256(("admin-rotation:" + initial_password).encode()).hexdigest()
                done = db.get(SystemSetting, "admin_password_rotation")
                if done is None or done.value != json.dumps(marker):
                    existing.password_hash = _hash(initial_password)
                    if done is None:
                        db.add(SystemSetting(key="admin_password_rotation", value=json.dumps(marker),
                                             updated_by="system", updated_at=datetime.utcnow()))
                    else:
                        done.value = json.dumps(marker)
            # Keep this isolated QA account aligned with its Render bootstrap secret.
            # This does not apply to any real or other test account.
            elif u["username"] == "test_operations_director" and initial_password:
                existing.password_hash = _hash(initial_password)
            # Other accounts retain the one-time bootstrap behavior.
            elif not existing.password_hash and initial_password:
                existing.password_hash = _hash(initial_password)
            if not existing.display_name:
                existing.display_name = u["display_name"]
            if not existing.role:
                existing.role = u["role"]
            if existing.is_active is None:
                existing.is_active = True
            if u.get("bound_warehouse") and not existing.bound_warehouse:
                existing.bound_warehouse = u["bound_warehouse"]
            if u.get("bound_zone") and not existing.bound_zone:
                existing.bound_zone = u["bound_zone"]
            if u["username"] == "qa_client":
                existing.client_warehouses = u.get("client_warehouses")
            if u["username"].startswith("test_"):
                # QA profiles are intentionally updated on each test deploy so role
                # and least-privilege permission changes reach already-created test accounts.
                existing.role = u["role"]
                existing.account_category = u.get("account_category", "employee")
                existing.permissions = json.dumps(u["permissions"]) if u.get("permissions") is not None else None
                if u.get("bound_warehouse"):
                    existing.bound_warehouse = u["bound_warehouse"]
                if u.get("bound_zone"):
                    existing.bound_zone = u["bound_zone"]

    if demo:
        _seed_demo_records(db)
    from backend.routers.employees import _create_employee_account
    # F-21: the boot session does not autoflush — write the links made above first, or SQL still sees those
    # employees without an account and their fallback login would overwrite the link to the named account
    db.flush()
    for emp in db.scalars(select(Employee).where(Employee.user_id.is_(None))).all():
        _create_employee_account(db, emp)

    # ── Operation types ─────────────────────────────────────────────────────
    seed_operation_types(db)

    # ── Starter skill catalogue (only while the catalogue is still empty; HR edits are never overwritten) ──
    from backend.models.qualification import Skill
    from backend.services.qualification import seed_catalogue
    if db.scalar(select(Skill.id).limit(1)) is None:
        seed_catalogue(db, "系统")
    from backend.seed.reverse_sops import seed_reverse_sop_templates
    seed_reverse_sop_templates(db)   # 逆向处理 SOP 模板（R01–R14 + 锂电池）：只建一次、不发布，质量负责人审核后发布
    from backend.seed.handbook_sops import seed_handbook_sop_templates
    seed_handbook_sop_templates(db)   # 现场基础教材 18 章（SOP 库的「教材」格式）：只建一次、不发布，审核后发布
    from backend.services.qualification import seed_default_requirements
    seed_default_requirements(db, "系统")   # 分级 / 功能测试 / 锂电池的默认技能要求：每个代码只建一次，HR 改了删了都不再补

    # ── HR defaults (create once; HR-owned edits are never overwritten) ──
    for grade in POSITION_GRADE_SEED:
        if db.scalar(select(PositionGrade.id).where(PositionGrade.code == grade["code"])) is None:
            db.add(PositionGrade(**grade, is_active=True, created_by="system"))
    official_minimum_wage_url = "https://www.gesetze-im-internet.de/milov5/BJNR10C0A0025.html"
    for rule in MINIMUM_WAGE_SEED:
        if db.scalar(select(MinimumWageRule.id).where(
            MinimumWageRule.scope == rule["scope"],
            MinimumWageRule.effective_from == rule["effective_from"],
        )) is None:
            own = ("source_url", "verified_on", "notes")   # a seed row may bring its own (the AÜG floor rows do)
            db.add(MinimumWageRule(
                **{k: v for k, v in rule.items() if k not in own},
                source_url=rule.get("source_url", official_minimum_wage_url),
                verified_on=rule.get("verified_on", date(2026, 10, 21)),
                notes=rule.get("notes", "一般法定最低工资。AÜG / 行业 Tarif 等更高规则须按实际适用范围另行登记。"),
                created_by="system",
            ))

    # ── Group companies (created once; 行政 completes registry data in 集团 › 公司) ──
    from backend.services.group import seed as seed_entities
    seed_entities(db)

    # ── Compliance obligations (only created once; 行政 edits are never overwritten) ──
    from backend.services.compliance_hub import seed as seed_compliance
    from backend.services.access import business_date as _bd
    seed_compliance(db, _bd())

    # ── Document templates (only created once; HR edits are never overwritten) ──
    from backend.seed.group_templates import TEMPLATES as GROUP_TEMPLATES
    from backend.seed.ops_templates import TEMPLATES as OPS_TEMPLATES
    from backend.seed.customer_templates import TEMPLATES as CUSTOMER_TEMPLATES
    for t in [*TEMPLATES, *GROUP_TEMPLATES, *OPS_TEMPLATES, *CUSTOMER_TEMPLATES]:
        if db.scalar(select(DocTemplate).where(DocTemplate.code == t["code"])) is None:
            db.add(DocTemplate(**t, updated_by="system"))

    # ── UI strings for the run-time translator + hand-made core translations (only added, never overwritten) ──
    from backend.routers.i18n import seed as seed_ui_translations
    seed_ui_translations(db)

    if demo:
        seed_qa_activity(db)

def _seed_demo_records(db: Session) -> None:
    """Demo / QA suppliers, warehouses and employees with their links (not after a test data purge)."""
    # ── Suppliers ────────────────────────────────────────────────────────────
    for s in SUPPLIERS:
        existing = db.scalar(select(Supplier).where(Supplier.code == s["code"]))
        if existing is None:
            # Only pass fields that exist on the Supplier model
            sup_fields = {k: v for k, v in s.items()
                          if k in ("code", "name", "supplier_type", "biz_line",
                                   "contact_person", "phone", "status", "rating", "notes")}
            sup = Supplier(**sup_fields)
            db.add(sup)
    db.flush()
    for u in USERS:
        if u.get("bound_supplier_code"):
            account = db.scalar(select(User).where(User.username == u["username"]))
            supplier = db.scalar(select(Supplier).where(Supplier.code == u["bound_supplier_code"]))
            if account and supplier and account.bound_supplier_id is None:
                account.bound_supplier_id = supplier.id

    # ── Warehouses ───────────────────────────────────────────────────────────
    for w in WAREHOUSES:
        existing = db.scalar(select(Warehouse).where(Warehouse.code == w["code"]))
        if existing is None:
            wh = Warehouse(**w)
            db.add(wh)
        elif w["code"].startswith("QA"):
            # Keep synthetic QA site metadata aligned across repeat deploys.
            for field, value in w.items():
                setattr(existing, field, value)

    # ── Employees ────────────────────────────────────────────────────────────
    for e in EMPLOYEES:
        existing = db.scalar(select(Employee).where(Employee.emp_no == e["emp_no"]))
        if existing is None:
            values = dict(e)
            supplier_code = values.pop("supplier_code", None)
            if supplier_code:
                values["supplier_id"] = db.scalar(select(Supplier.id).where(Supplier.code == supplier_code))
            emp = Employee(**values)
            db.add(emp)
    db.flush()
    # Synthetic supplier workers are assigned to separate test sites.
    qa_employee_sites = {"TEST-QA-SUP-001": "QA2", "TEST-QA-SUP-002": "QA3"}
    for emp_no, warehouse_code in qa_employee_sites.items():
        test_employee = db.scalar(select(Employee).where(Employee.emp_no == emp_no))
        if test_employee:
            test_employee.primary_warehouse = warehouse_code

    # Seed accounts use the same explicit employee link required for attendance.
    qa_role_accounts = {
        f"TEST-QA-ROLE-{i:02d}": username
        for i, username in enumerate([
            "test_warehouse_leader", "test_warehouse_manager", "test_regional_manager", "test_chairman",
            "test_ceo", "test_operations_director", "test_hr_director", "test_finance_director",
            "test_hr_assistant", "test_finance_assistant", "test_admin_secretary", "test_tech_support", "test_worker",
        ], start=1)
    }
    for emp_no, username in {"EMP-ZY-001": "zhouyang", "TEST-QA-001": "qa_employee", **qa_role_accounts}.items():
        emp = db.scalar(select(Employee).where(Employee.emp_no == emp_no))
        account = db.scalar(select(User).where(User.username == username))
        if emp and account and not db.scalar(
            select(Employee.id).where(Employee.user_id == account.id)
        ):
            linked_account = db.get(User, emp.user_id) if emp.user_id is not None else None
            is_seeded_fallback = linked_account is not None and _is_fallback_login(linked_account, emp)
            if emp.user_id is None or is_seeded_fallback:
                # Earlier seed runs could create a random employee_* login before the
                # named QA users were included. Retire that fallback and link the
                # employee record to the explicitly seeded role account.
                if is_seeded_fallback:
                    linked_account.is_active = False
                    linked_account.account_category = "unassigned"
                emp.user_id = account.id
                account.account_category = "employee"


def seed_qa_activity(db: Session) -> None:
    """Idempotently add TEST-only customers, workers, sites, and activity."""
    from datetime import datetime
    from backend.models.clock import ClockEvent
    from backend.models.container import ContainerRecord
    from backend.models.finance import Customer
    from backend.models.operation import OperationLog, QualityEvent
    from backend.models.timesheet import Timesheet
    from backend.models.verification import VerificationCase

    day = date.today()
    prev = date.fromordinal(day.toordinal() - 1)
    sites = {
        "QA1": (51.4556, 7.0116, "TEST-鲁尔东"),
        "QA2": (51.4344, 6.7623, "TEST-鲁尔西"),
        "QA3": (50.9375, 6.9603, "TEST-南部"),
    }
    own_a = db.scalar(select(Employee).where(Employee.emp_no == "TEST-QA-001"))
    own_b = db.scalar(select(Employee).where(Employee.emp_no == "TEST-QA-002"))
    own_c = db.scalar(select(Employee).where(Employee.emp_no == "TEST-QA-003"))
    emp_a = db.scalar(select(Employee).where(Employee.emp_no == "TEST-QA-SUP-001"))
    emp_b = db.scalar(select(Employee).where(Employee.emp_no == "TEST-QA-SUP-002"))
    sup_a = db.scalar(select(Supplier).where(Supplier.code == "QA-SUP-001"))
    sup_b = db.scalar(select(Supplier).where(Supplier.code == "QA-SUP-002"))
    op_pack = db.scalar(select(OperationType).where(OperationType.code == "PACK"))
    op_pick = db.scalar(select(OperationType).where(OperationType.code == "PICK"))
    required = (own_a, own_b, own_c, emp_a, emp_b, sup_a, sup_b, op_pack, op_pick)
    if not all(required):
        return

    customer_data = [
        ("TEST Amazon DE", "QA1,QA2", "TEST customer for Ruhr East and West sites"),
        ("TEST TEMU DE", "QA2,QA3", "TEST customer for West and South sites"),
        ("TEST Zalando DE", "QA3", "TEST customer for South site"),
    ]
    customers = {}
    for name, warehouse_codes, notes in customer_data:
        customer = db.scalar(select(Customer).where(Customer.name == name))
        if customer is None:
            customer = Customer(name=name, country="DE", payment_days=30,
                warehouse_codes=warehouse_codes, is_active=True, notes=notes)
            db.add(customer)
            db.flush()
        customers[name] = customer

    # 0.9 甲方 ∩ 仓库: qa_client is TEST Amazon DE's account. Unbound it would see nothing at the shared sites QA2 / QA3
    # (only QA1, where Amazon is the single customer). Added once; a binding an admin changed later is kept.
    from backend.models.domain import ClientAccountCustomer
    qa_client = db.scalar(select(User).where(User.username == "qa_client", User.role == "client"))
    if qa_client is not None and db.scalar(select(ClientAccountCustomer.id).where(
            ClientAccountCustomer.user_id == qa_client.id).limit(1)) is None:
        db.add(ClientAccountCustomer(user_id=qa_client.id, customer_id=customers["TEST Amazon DE"].id))
        db.flush()

    def add_op(ref, employee, operation, quantity, hours, workday, source, reference, warehouse_code, client):
        row = db.scalar(select(OperationLog).where(
            OperationLog.source == source, OperationLog.external_ref == ref))
        if row is not None:
            row.employee_id = employee.id
            row.emp_no = employee.emp_no
            row.emp_name = employee.name
            row.supplier_id = employee.supplier_id
            row.op_type_id = operation.id
            row.op_code = operation.code
            row.op_label = operation.name
            row.work_date = workday
            row.warehouse_code = warehouse_code
            row.client = client
            row.ref_no = reference
            row.qty = quantity
            row.hours = hours
            row.status = "confirmed"
            row.notes = "TEST：功能验证样本"
        if row is None:
            row = OperationLog(
                op_no=ref.replace("TEST-QA-", "TQA-")[:20], employee_id=employee.id,
                emp_no=employee.emp_no, emp_name=employee.name, supplier_id=employee.supplier_id,
                op_type_id=operation.id, op_code=operation.code, op_label=operation.name,
                work_date=workday, warehouse_code=warehouse_code, client=client, ref_no=reference,
                qty=quantity, error_qty=0, hours=hours, source=source, external_ref=ref,
                status="confirmed", confirmed_by="TEST QA", confirmed_at=datetime.utcnow(),
                created_by="TEST QA", notes="TEST：功能验证样本",
            )
            db.add(row)
            db.flush()
        return row

    personal = add_op("TEST-QA-REPORT-001", own_a, op_pack, 160, 2, day, "worker_report",
        "TEST-QA-WAVE-001", "QA1", "TEST Amazon DE")
    add_op("TEST-QA-TERMINAL-001", own_a, op_pack, 168, 2, day, "terminal_scan",
        "TEST-QA-WAVE-001", "QA1", "TEST Amazon DE")
    add_op("TEST-QA-OWNB-001", own_b, op_pick, 220, 2, day, "worker_report",
        "TEST-QA-ORDER-002", "QA2", "TEST TEMU DE")
    add_op("TEST-QA-SUPA-001", emp_a, op_pick, 240, 2, day, "worker_report",
        "TEST-QA-ORDER-A-001", "QA2", "TEST Amazon DE")
    add_op("TEST-QA-SUPB-001", emp_b, op_pick, 210, 2, prev, "worker_report",
        "TEST-QA-ORDER-B-001", "QA3", "TEST Zalando DE")
    add_op("TEST-QA-OWNC-001", own_c, op_pack, 130, 2, prev, "worker_report",
        "TEST-QA-ORDER-003", "QA3", "TEST TEMU DE")
    add_op("TEST-QA-REPORT-002", own_a, op_pick, 180, 2, prev, "worker_report",
        "TEST-QA-WAVE-000", "QA1", "TEST Amazon DE")

    clock_workers = [
        (own_a, "QA1", "08:05:00", "16:35:00"),
        (own_b, "QA2", "08:12:00", "16:42:00"),
        (own_c, "QA3", "08:20:00", "16:50:00"),
    ]
    for employee, warehouse_code, clock_in, clock_out in clock_workers:
        latitude, longitude, _zone = sites[warehouse_code]
        for kind, clock in (("in", clock_in), ("out", clock_out)):
            exists = db.scalar(select(ClockEvent.id).where(
                ClockEvent.employee_id == employee.id, ClockEvent.work_date == day,
                ClockEvent.clock_type == kind, ClockEvent.clock_time == clock))
            if exists is None:
                db.add(ClockEvent(employee_id=employee.id, emp_name=employee.name, work_date=day,
                    clock_type=kind, clock_time=clock, warehouse_code=warehouse_code,
                    latitude=latitude, longitude=longitude, accuracy_m=18, distance_m=42))

    timesheet_data = [
        ("TEST-QA-TS-OWN-001", own_a, None, "booked", 17.50, 8.0, 140.0, "QA1"),
        ("TEST-QA-TS-OWN-002", own_b, None, "draft", 18.00, 8.0, 144.0, "QA2"),
        ("TEST-QA-TS-OWN-003", own_c, None, "booked", 19.00, 8.0, 152.0, "QA3"),
        ("TEST-QA-TS-SUPA-001", emp_a, sup_a.id, "wh_pending", 18.00, 8.0, 144.0, "QA2"),
        ("TEST-QA-TS-SUPB-001", emp_b, sup_b.id, "wh_pending", 19.00, 7.5, 142.5, "QA3"),
    ]
    for number, employee, supplier_id, state, rate, hours, amount, warehouse_code in timesheet_data:
        existing_sheet = db.scalar(select(Timesheet).where(Timesheet.ts_no == number))
        if existing_sheet is not None:
            existing_sheet.employee_id = employee.id
            existing_sheet.emp_no = employee.emp_no
            existing_sheet.emp_name = employee.name
            existing_sheet.supplier_id = supplier_id
            existing_sheet.source_type = employee.source_type
            existing_sheet.biz_line = "QA"
            existing_sheet.work_date = day
            existing_sheet.warehouse_code = warehouse_code
            existing_sheet.hours = hours
            existing_sheet.base_rate = rate
            existing_sheet.amount_hourly = amount
            existing_sheet.amount_total = amount
            existing_sheet.approval_status = state
        else:
            db.add(Timesheet(ts_no=number, employee_id=employee.id, emp_no=employee.emp_no,
                emp_name=employee.name, emp_grade=employee.grade, source_type=employee.source_type,
                supplier_id=supplier_id, biz_line="QA", work_date=day, warehouse_code=warehouse_code,
                start_time="08:00", end_time="16:30", hours=hours, break_minutes=30,
                settlement_type="hourly", base_rate=rate, amount_hourly=amount, amount_total=amount,
                approval_status=state, notes="TEST：跨仓工时审批流程样本"))

    containers = [
        ("TEST-QA-CN-001", "TEST-ABCD1234567", "QA1", own_a, emp_a, "40GP", "unload"),
        ("TEST-QA-CN-002", "TEST-EFGH7654321", "QA2", own_b, emp_a, "20GP", "load"),
        ("TEST-QA-CN-003", "TEST-IJKL1234567", "QA3", own_c, emp_b, "45HC", "unload"),
    ]
    for cn_no, container_no, warehouse_code, worker_1, worker_2, container_type, load_type in containers:
        if db.scalar(select(ContainerRecord.id).where(ContainerRecord.cn_no == cn_no)) is None:
            db.add(ContainerRecord(cn_no=cn_no, container_no=container_no, work_date=day,
                warehouse_code=warehouse_code, biz_line="QA", container_type=container_type, load_type=load_type,
                group_no="TEST-QA-" + warehouse_code, group_size=2,
                worker_ids=f"[{worker_1.id},{worker_2.id}]", start_time="08:15", end_time="10:15",
                client_revenue=420, group_pay=180, split_method="equal", is_split_to_timesheet=False,
                approval_status="pending", seal_no="TEST-SEAL-" + warehouse_code,
                video_recorded=True, notes="TEST：多仓团队作业样本"))

    if db.scalar(select(QualityEvent.id).where(QualityEvent.ref_no == "TEST-QA-QUALITY-001")) is None:
        db.add(QualityEvent(employee_id=emp_a.id, emp_name=emp_a.name, supplier_id=sup_a.id,
            event_date=day, warehouse_code="QA2", client="TEST Amazon DE", event_type="mispick",
            severity="minor", qty=1, deduction=5, ref_no="TEST-QA-QUALITY-001",
            description="TEST：1 件错拣复核事件，用于质量流程展示。", created_by="TEST QA"))

    if db.scalar(select(VerificationCase.id).where(VerificationCase.case_no == "TEST-QA-VERIFY-001")) is None:
        db.add(VerificationCase(case_no="TEST-QA-VERIFY-001", reference_type="operation",
            reference_id=personal.id, kind="piece", revision_no=1, employee_id=own_a.id,
            emp_no=own_a.emp_no, emp_name=own_a.name, biz_line="QA", warehouse_code="QA1",
            client_name="TEST Amazon DE", work_date=day, source_system="TEST",
            source_event_id="TEST-QA-REPORT-001",
            source_snapshot={"qty": 160, "unit": "件", "hours": 2, "source": "worker_report"},
            worker_status="pending", client_status="pending", employer_status="pending",
            status="pending"))
    db.flush()
    seed_qa_lifecycle_data(db, day, own_a, own_b, own_c, emp_a, emp_b, sup_a, sup_b, customers)

def seed_qa_lifecycle_data(db: Session, day: date, own_a: Employee, own_b: Employee, own_c: Employee,
                           emp_a: Employee, emp_b: Employee, sup_a: Supplier, sup_b: Supplier,
                           customers: dict) -> None:
    """Create linked, TEST-only onboarding, contract, work, and settlement scenarios."""
    from datetime import datetime, timedelta
    from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkAssignment, WorkPackage
    from backend.models.finance import Invoice
    from backend.models.hr_management import (
        CompensationStructure, EmployeeCompensation, EmployeeOnboardingTask,
        EmployeePPEIssue, EmployeeTrainingRecord, MonthlyRewardPointAccrual,
        OvertimeMonthlyRule, TimeAccountEntry,
    )
    from backend.models.personnel import EmployeeContract, EmployeeEvent
    from backend.models.settlement import EmployeeSettlement, ProjectSettlement, SupplierSettlement
    from backend.models.timesheet import Timesheet
    from backend.services.hr_management import ensure_onboarding_tasks

    now = datetime.utcnow()
    actor = "TEST QA seed"
    previous_month_end = date(day.year, day.month, 1) - timedelta(days=1)
    period_start = previous_month_end.replace(day=1)
    period = period_start.strftime("%Y-%m")

    # ── Employment path: trial contract -> formal contract ───────────────────
    trial_no = "TEST-QA-CONTRACT-TRIAL-001"
    trial = db.scalar(select(EmployeeContract).where(EmployeeContract.contract_no == trial_no))
    if trial is None:
        trial = EmployeeContract(
            employee_id=own_a.id, contract_no=trial_no, contract_type="befristet",
            position=own_a.position, warehouse_code="QA1", start_date=day - timedelta(days=120),
            end_date=day - timedelta(days=106), probation_end=day - timedelta(days=106),
            weekly_hours=40, workdays_per_week=5, hourly_rate=17.5, vacation_days=24,
            notice_period="TEST: 2 Wochen in der Probezeit", status="ended",
            signed_date=day - timedelta(days=120), notes="TEST-only trial contract; no legal effect.",
            created_by=actor,
        )
        db.add(trial)
        db.flush()
    formal_no = "TEST-QA-CONTRACT-REGULAR-001"
    formal = db.scalar(select(EmployeeContract).where(EmployeeContract.contract_no == formal_no))
    if formal is None:
        formal = EmployeeContract(
            employee_id=own_a.id, contract_no=formal_no, parent_id=trial.id,
            contract_type="unbefristet", position=own_a.position, warehouse_code="QA1",
            start_date=day - timedelta(days=105), probation_end=day - timedelta(days=21),
            weekly_hours=40, workdays_per_week=5, hourly_rate=17.5, vacation_days=24,
            notice_period="TEST: 4 Wochen zum Monatsende", status="active",
            signed_date=day - timedelta(days=105), notes="TEST-only regular contract following trial.",
            created_by=actor,
        )
        db.add(formal)
        db.flush()
    if db.scalar(select(EmployeeEvent.id).where(EmployeeEvent.contract_id == formal.id)) is None:
        db.add(EmployeeEvent(
            employee_id=own_a.id, event_type="contract", event_date=day - timedelta(days=105),
            title="TEST：试工期通过，转签正式合同",
            details=json.dumps({"trial_contract": trial_no, "formal_contract": formal_no}, ensure_ascii=False),
            contract_id=formal.id, created_by=actor,
        ))

    draft_no = "TEST-QA-CONTRACT-DRAFT-002"
    if db.scalar(select(EmployeeContract.id).where(EmployeeContract.contract_no == draft_no)) is None:
        db.add(EmployeeContract(
            employee_id=own_b.id, contract_no=draft_no, contract_type="befristet",
            position=own_b.position, warehouse_code="QA2", start_date=day,
            end_date=day + timedelta(days=90), probation_end=day + timedelta(days=30),
            weekly_hours=35, workdays_per_week=5, hourly_rate=18, vacation_days=24,
            notice_period="TEST: Entwurf", status="draft",
            notes="TEST-only draft awaiting signature.", created_by=actor,
        ))

    # ── Readiness: one worker ready, one still blocked on key steps ──────────
    ensure_onboarding_tasks(db, own_a, actor)
    ensure_onboarding_tasks(db, own_b, actor)
    ready_codes = {"employment_terms", "work_authorization", "workplace_safety",
                   "site_sop", "clocking_training", "ppe_setup", "payroll_setup"}
    tasks_a = db.scalars(select(EmployeeOnboardingTask).where(
        EmployeeOnboardingTask.employee_id == own_a.id)).all()
    for task in tasks_a:
        if task.task_code in ready_codes and task.status == "pending":
            task.status, task.completed_at, task.completed_by = "completed", now, actor

    # ── Required induction and protective equipment ─────────────────────────
    training_specs = [
        (own_a, "TEST QA 职业安全与现场培训", "safety", day - timedelta(days=20), day + timedelta(days=345)),
        (own_a, "TEST QA 仓库 SOP 与工时培训", "onboarding", day - timedelta(days=18), day + timedelta(days=347)),
        (own_c, "TEST QA 高处作业复训", "safety", day - timedelta(days=400), day - timedelta(days=35)),
    ]
    for employee, title, category, completed_on, valid_until in training_specs:
        if db.scalar(select(EmployeeTrainingRecord.id).where(
            EmployeeTrainingRecord.employee_id == employee.id,
            EmployeeTrainingRecord.title == title,
        )) is None:
            db.add(EmployeeTrainingRecord(
                employee_id=employee.id, title=title, category=category,
                completed_on=completed_on, valid_until=valid_until,
                trainer="TEST QA 培训员", result="completed",
                notes="TEST-only training record for readiness and expiry screens.",
                created_by=actor,
            ))

    ppe_specs = [
        (own_a, "SAFETY-SHOES", "安全鞋", "42", "issued", True),
        (own_a, "HI-VIS-VEST", "高可视背心", "L", "issued", True),
        (own_b, "SAFETY-SHOES", "安全鞋", "41", "issued", False),
        (own_c, "EAR-PROTECTOR", "听力防护用品", None, "damaged", False),
    ]
    for employee, item_code, item_name, size, status, acknowledged in ppe_specs:
        row = db.scalar(select(EmployeePPEIssue).where(
            EmployeePPEIssue.employee_id == employee.id,
            EmployeePPEIssue.item_code == item_code,
        ))
        if row is None:
            db.add(EmployeePPEIssue(
                employee_id=employee.id, item_code=item_code, item_name=item_name, size=size,
                quantity=1, warehouse_code=employee.primary_warehouse, issued_on=day - timedelta(days=5),
                status=status, required=True,
                acknowledged_at=now if acknowledged else None,
                acknowledged_by=employee.name if acknowledged else None,
                issued_by=actor, notes="TEST-only PPE lifecycle record.",
            ))

    # ── Compensation, time account, and the 173h × 200h reward example ──────
    structure_code = "TEST-QA-HOURLY-001"
    structure = db.scalar(select(CompensationStructure).where(CompensationStructure.code == structure_code))
    if structure is None:
        structure = CompensationStructure(
            code=structure_code, name="TEST QA Stundenlohn P2",
            grade_code="P2", employment_type="hourly", currency="EUR",
            base_hourly_rate=17.5, components_json="[]", tariff_reference="TEST only",
            effective_from=day - timedelta(days=180), is_active=True,
            notes="TEST-only compensation structure.", created_by=actor,
        )
        db.add(structure)
        db.flush()
    if db.scalar(select(EmployeeCompensation.id).where(
        EmployeeCompensation.employee_id == own_a.id,
        EmployeeCompensation.structure_id == structure.id,
    )) is None:
        db.add(EmployeeCompensation(
            employee_id=own_a.id, structure_id=structure.id, grade_code="P2",
            effective_from=day - timedelta(days=105), base_hourly_rate=17.5,
            components_json="[]", status="active", notes="TEST-only assigned compensation.",
            created_by=actor,
        ))

    overtime_rule = db.scalar(select(OvertimeMonthlyRule).where(
        OvertimeMonthlyRule.employee_id == own_a.id, OvertimeMonthlyRule.period == period,
    ))
    if overtime_rule is None:
        db.add(OvertimeMonthlyRule(
            employee_id=own_a.id, period=period, contracted_hours=173,
            settlement="points", conversion_base=12,
            notes="TEST: 200 approved hours; 27 hours beyond the contract × 12 points.",
            created_by=actor, updated_by=actor,
        ))
    reward = db.scalar(select(MonthlyRewardPointAccrual).where(
        MonthlyRewardPointAccrual.employee_id == own_a.id,
        MonthlyRewardPointAccrual.period == period,
    ))
    if reward is None:
        db.add(MonthlyRewardPointAccrual(
            employee_id=own_a.id, period=period, contracted_hours=173,
            approved_hours=200, overtime_hours=27, conversion_base=12,
            reward_points=324, source_timesheet_count=25, status="approved",
            calculated_by=actor, approved_by=actor, approved_at=now,
            decision_note="TEST-only; internal reward points, never payroll.",
        ))
    # The 27 hours paid out as points leave the Zeitkonto, as an approval in the app would book it.
    if db.scalar(select(TimeAccountEntry.id).where(
        TimeAccountEntry.employee_id == own_a.id,
        TimeAccountEntry.reason == f"TEST-QA points conversion {period}",
    )) is None:
        db.add(TimeAccountEntry(
            employee_id=own_a.id, entry_date=day, entry_type="points_conversion",
            hours_delta=-27, reason=f"TEST-QA points conversion {period}",
            status="approved", created_by=actor, approved_by=actor, approved_at=now,
        ))

    # ── Customer agreements, warehouse links, packages, and assignments ──────
    customer_specs = [
        (customers["TEST Amazon DE"], "QA1", "TEST-QA-CC-AUEG-001", "aueg", own_a, "our_company", None),
        (customers["TEST TEMU DE"], "QA2", "TEST-QA-CC-WERK-001", "werkvertrag", emp_a, "subcontractor", sup_a.id),
        (customers["TEST Zalando DE"], "QA3", "TEST-QA-CC-DIENST-001", "dienstvertrag", emp_b, "subcontractor", sup_b.id),
    ]
    for customer, warehouse_code in [
        (customers["TEST Amazon DE"], "QA1"), (customers["TEST Amazon DE"], "QA2"),
        (customers["TEST TEMU DE"], "QA2"), (customers["TEST TEMU DE"], "QA3"),
        (customers["TEST Zalando DE"], "QA3"),
    ]:
        if db.scalar(select(CustomerWarehouseLink.id).where(
            CustomerWarehouseLink.customer_id == customer.id,
            CustomerWarehouseLink.warehouse_code == warehouse_code,
        )) is None:
            db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code=warehouse_code))
    db.flush()

    for customer, warehouse_code, contract_no, model, employee, employer_type, supplier_id in customer_specs:
        contract = db.scalar(select(CustomerContract).where(CustomerContract.contract_no == contract_no))
        if contract is None:
            contract = CustomerContract(
                contract_no=contract_no, customer_id=customer.id,
                title=f"TEST QA {model.upper()} service agreement",
                delivery_model=model, effective_from=period_start,
                settlement_cycle="monthly", payment_terms_days=30, currency="EUR",
                status="active", notes="TEST-only agreement; no legal or commercial effect.",
            )
            db.add(contract)
            db.flush()
        package_no = contract_no.replace("CONTRACT", "PACKAGE")
        package = db.scalar(select(WorkPackage).where(WorkPackage.package_no == package_no))
        if package is None:
            package = WorkPackage(
                package_no=package_no, customer_contract_id=contract.id, customer_id=customer.id,
                warehouse_code=warehouse_code, name=f"TEST QA {warehouse_code} warehouse operations",
                service_line="warehouse_ops", delivery_model=model, effective_from=period_start,
                status="active", external_project_key=package_no,
                notes="TEST-only work package.", capture_profile={}, client_reporting_profile={},
            )
            db.add(package)
            db.flush()
        assignment = db.scalar(select(WorkAssignment).where(
            WorkAssignment.employee_id == employee.id,
            WorkAssignment.work_package_id == package.id,
        ))
        if assignment is None:
            assignment = WorkAssignment(
                employee_id=employee.id, work_package_id=package.id, warehouse_code=warehouse_code,
                employer_type=employer_type, supplier_id=supplier_id,
                project_duration="ongoing", effective_from=period_start,
                planned_weekly_hours=40, status="active",
                notes="TEST-only assignment linked to customer contract and warehouse.",
            )
            db.add(assignment)
            db.flush()

        # A month of linked, approved time records makes settlement and reporting usable.
        if employee.id == own_a.id:
            for index in range(25):
                ts_no = f"TQA{period_start.strftime('%y%m')}{index + 1:02d}"
                if db.scalar(select(Timesheet.id).where(Timesheet.ts_no == ts_no)) is None:
                    workday = period_start + timedelta(days=index)
                    db.add(Timesheet(
                        ts_no=ts_no, employee_id=employee.id, emp_no=employee.emp_no,
                        emp_name=employee.name, emp_grade=employee.grade,
                        source_type="own", supplier_id=None, biz_line="QA",
                        work_package_id=package.id, work_assignment_id=assignment.id,
                        work_date=workday, warehouse_code=warehouse_code,
                        start_time="08:00", end_time="16:30", hours=8, break_minutes=30,
                        settlement_type="hourly", base_rate=17.5,
                        amount_hourly=140, amount_total=140,
                        approval_status="booked", wh_approver=actor, wh_approved_at=now,
                        fin_approver=actor, fin_approved_at=now,
                        notes="TEST-only approved 8h timesheet.",
                    ))

    db.flush()

    # ── Finance and settlement records based on the test work package ─────────
    emp_settle_no = f"TEST-QA-EMP-{period.replace('-', '')}-001"
    if db.scalar(select(EmployeeSettlement.id).where(EmployeeSettlement.settle_no == emp_settle_no)) is None:
        db.add(EmployeeSettlement(
            settle_no=emp_settle_no, period=period, employee_id=own_a.id,
            emp_no=own_a.emp_no, emp_name=own_a.name, grade=own_a.grade,
            biz_line="QA", warehouse_code="QA1", settlement_type="hourly",
            timesheet_count=25, total_hours=200, total_pieces=0,
            base_pay=3500, bonus_pay=0, deduction=0, gross_pay=3500,
            social_cost=735, vacation_cost=350, sick_cost=175, mgmt_cost=280,
            total_cost=5040, status="draft", notes="TEST-only 25 approved shifts.",
        ))
    sup_settle_no = f"TEST-QA-SUP-{period.replace('-', '')}-001"
    if db.scalar(select(SupplierSettlement.id).where(SupplierSettlement.settle_no == sup_settle_no)) is None:
        db.add(SupplierSettlement(
            settle_no=sup_settle_no, period=period, supplier_id=sup_a.id,
            supplier_name=sup_a.name, biz_line="QA", employee_count=1,
            timesheet_count=8, total_hours=64, total_amount=1152,
            invoice_no=f"TEST-QA-SUP-INV-{period.replace('-', '')}",
            invoice_date=previous_month_end, invoice_amount=1152,
            status="invoiced", notes="TEST-only supplier invoice and settlement sample.",
        ))
    project_no = f"TQA-PROJ-{period.replace('-', '')}-001"
    if db.scalar(select(ProjectSettlement.id).where(ProjectSettlement.settle_no == project_no)) is None:
        revenue, own_cost, supplier_cost = 15000.0, 5040.0, 1152.0
        total_cost = own_cost + supplier_cost
        db.add(ProjectSettlement(
            settle_no=project_no, period=period, warehouse_code="QA1", biz_line="QA",
            client_revenue=revenue, own_labor_cost=own_cost, supplier_labor_cost=supplier_cost,
            total_labor_cost=total_cost, gross_profit=revenue - total_cost,
            gross_margin=(revenue - total_cost) / revenue,
            status="draft", notes="TEST-only project margin linked to QA activity.",
        ))

    customer = customers["TEST Amazon DE"]
    invoice = db.scalar(select(Invoice).where(Invoice.purchase_order == f"TEST-QA-PO-{period.replace('-', '')}"))
    if invoice is None:
        net = 15000.0
        invoice = Invoice(
            customer_id=customer.id, customer_name=customer.name,
            customer_address="TEST Straße 1, 45127 Essen, Deutschland",
            customer_vat_id="TEST-DE000000000", period_from=period_start,
            period_to=previous_month_end, issue_date=None, due_date=None,
            purchase_order=f"TEST-QA-PO-{period.replace('-', '')}",
            document_type="service_invoice", supply_type="service",
            tax_treatment="domestic_standard", delivery_country="DE",
            lines=json.dumps([{"description": "TEST warehouse operations", "qty": 1,
                               "unit": "month", "unit_price": net, "amount": net,
                               "source": "TEST-QA", "warehouse": "QA1"}], ensure_ascii=False),
            net=net, vat_rate=0.19, vat=net * 0.19, gross=net * 1.19,
            reverse_charge=False, status="draft",
            notes="TEST-only draft invoice; not a payable customer document.",
            created_by=actor,
        )
        db.add(invoice)
    db.flush()
    print(f"TEST QA lifecycle seed completed for period {period}: trial-to-formal contracts, onboarding, training, PPE, 25 linked timesheets, settlements, project margin and invoice.")
