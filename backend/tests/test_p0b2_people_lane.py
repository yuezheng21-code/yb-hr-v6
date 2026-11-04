"""实施总计划阶段 0 第二批，人员这条线（复查 R-P1、R-P2、R-P4、R-P5，stock 名字 R-M10 / R-W1 / R-P6，文档 0.18）。
一个复查结果至少一个测试；每个测试在 HEAD 16d3799 上失败、改完通过：
- R-P1：信函附件选人事文件只给 HR，并且在 HR 自己的范围内；病假条（AU）当信函文件或回执，对 HR 以外的人不存在（404）
- R-P2：花名册给 HR 以外的人不带任何病假或缺勤数字；页面只有 HR 有这一列
- R-P4：Rental 579 员工职级对不上任何 GVP 等级时，底线是 GVP 入门等级（最低的 GVP 规则）；影响清单列「职级未对应 GVP 等级」
- R-P5：离职收回的 WMS 撤销先写待办标记（和 HR 的改动同一次提交）；后台线程丢了（服务重启），每小时任务补做
- stock 的名字：HR 前端、WMS 提示一律「自营仓（暂不开放）」/「自营仓不接 HR 作业」
- 0.18：三份文档改完，A、B、C 文首指向实施总计划，总计划 3.1 每项有「实施状态」"""
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.group import LegalEntity
from backend.models.hr_management import MinimumWageRule
from backend.models.mail import PostalLetter
from backend.models.message import SystemMessage
from backend.models.personnel import EmployeeContract, EmployeeDocument, FileBlob, LeaveRecord
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.routers import hr_management as H
from backend.routers import mail as MAIL
from backend.routers import personnel as P
from backend.seed.init_data import MINIMUM_WAGE_SEED
from backend.services import terminations as T
from backend.services import wms_sso
from backend.services import labor_law as LL
from backend.services.labor_law import minimum_wage_floor

ROOT = Path(__file__).resolve().parents[2]
MGR_PERMS = ["employees.read", "personnel.read", "personnel.request", "personnel.approve", "changes.read", "hr.roster.read"]
HR_PERMS = MGR_PERMS + ["employees.write"]
ADDRESS = "Musterstr. 1\n12345 Unna"


def account(name, role, permissions, warehouse=None):
    return SimpleNamespace(id=None, username=name, display_name=name, role=role, permissions=json.dumps(permissions),
                           bound_supplier_id=None, bound_warehouse=warehouse, bound_biz_line=None, bound_zone=None)


def memory_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def code(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except HTTPException as exc:
        return exc.status_code
    return 200


# ── R-P1: a sick note never leaves HR through the letter route ────────────────────────────────────────────────────────
class LetterSickNoteTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.db = memory_db()
        self.db.add_all([Warehouse(code="UNA", name="Unna", status="active"), Warehouse(code="OTH", name="Other", status="active")])
        self.emp = Employee(emp_no="E1", name="Max Muster", status="active", source_type="own", primary_warehouse="UNA")
        self.db.add(self.emp)
        self.mgr = User(username="mgr", password_hash="x", display_name="Mgr", role="mgr", is_active=True, bound_warehouse="UNA")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin", is_active=True)
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr", is_active=True)
        self.hr_other = User(username="hr2", password_hash="x", display_name="HR Other", role="hr", is_active=True,
                             bound_warehouse="OTH")
        self.db.add_all([self.mgr, self.fin, self.hr, self.hr_other])
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.emp.id, contract_no="C1", contract_type="unbefristet",
                                     start_date=date(2026, 1, 1), hourly_rate=15.0, status="active"))
        self.db.commit()
        requester = account("req", "mgr", MGR_PERMS, "UNA")
        self.sick = P._request_approval(self.db, self.emp, "leave", {"leave_type": "krank", "start_date": "2026-12-07",
                                                                     "end_date": "2026-12-09", "days": 3}, requester)
        self.db.commit()
        self.au_blob = self.blob(b"AU-BYTES", uploaded_by="hr")
        self.au = self.document(self.au_blob, "AU-Bescheinigung", approval_id=self.sick.id, event_id=self.sick.request_event_id)
        self.contract_doc = self.document(self.blob(b"VERTRAG", uploaded_by="hr"), "Arbeitsvertrag", category="contract")

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def blob(self, data, uploaded_by):
        b = FileBlob(filename="x.pdf", content_type="application/pdf", size=len(data), sha256="x" * 64, data=data,
                     uploaded_by=uploaded_by)
        self.db.add(b)
        self.db.commit()
        return b

    def document(self, blob, title, category="leave", **links):
        d = EmployeeDocument(employee_id=self.emp.id, category=category, title=title, file_id=blob.id, source="upload", **links)
        self.db.add(d)
        self.db.commit()
        return d

    def letter(self, user, attachment=None):
        return MAIL.create_letter(MAIL.LetterIn(recipient_name="Max Muster", recipient_address=ADDRESS, subject="Brief",
                                                kind="standard", attachment=attachment), user, self.db)

    def test_rp1_manager_cannot_attach_any_personnel_document(self):
        """Probe test_p1_letter_route_still_serves_the_sick_note: on HEAD a mgr got the AU bytes through a letter."""
        for doc in (self.au, self.contract_doc):
            self.assertEqual(code(self.letter, self.mgr, f"document:{doc.id}"), 403)
            self.assertEqual(code(self.letter, self.fin, f"document:{doc.id}"), 403)
        self.assertEqual(self.db.scalars(select(PostalLetter)).all(), [])

    def test_rp1_hr_letter_with_a_sick_note_does_not_exist_outside_hr(self):
        letter = self.letter(self.hr, f"document:{self.au.id}")
        self.assertEqual(letter["file_id"], self.au_blob.id)
        self.assertEqual(MAIL.letter_file(letter["id"], False, self.hr, self.db).body, b"AU-BYTES")   # HR keeps it
        self.assertIn(letter["id"], [l["id"] for l in MAIL.letters(None, 300, self.hr, self.db)])
        for outsider in (self.mgr, self.fin):
            self.assertNotIn(letter["id"], [l["id"] for l in MAIL.letters(None, 300, outsider, self.db)])
            self.assertEqual(code(MAIL.letter_file, letter["id"], False, outsider, self.db), 404)
            self.assertEqual(code(MAIL.dispatch, letter["id"], outsider, self.db), 404)
            self.assertEqual(code(MAIL.track, letter["id"], MAIL.TrackIn(tracking_no="RR1"), outsider, self.db), 404)

    def test_rp1_ordinary_letters_unchanged_for_other_roles(self):
        letter = self.letter(self.hr, f"document:{self.contract_doc.id}")
        self.assertTrue(letter["requires_wet_signature"])   # a contract still needs the wet signature
        self.assertIn(letter["id"], [l["id"] for l in MAIL.letters(None, 300, self.mgr, self.db)])
        self.assertEqual(MAIL.letter_file(letter["id"], False, self.mgr, self.db).body, b"VERTRAG")

    def test_rp1_proof_is_an_own_file_and_never_a_sick_note(self):
        """A bare FileBlob id as 回执 turned 「看回执」 into a download of any stored file, the AU included."""
        letter = self.letter(self.mgr)
        MAIL.dispatch(letter["id"], self.mgr, self.db)
        self.assertEqual(code(MAIL.track, letter["id"], MAIL.TrackIn(proof_file_id=self.au_blob.id), self.mgr, self.db), 403)
        self.assertIsNone(self.db.get(PostalLetter, letter["id"]).proof_file_id)
        own = self.blob(b"RUECKSCHEIN", uploaded_by="Mgr")
        MAIL.track(letter["id"], MAIL.TrackIn(status="delivered", proof_file_id=own.id), self.mgr, self.db)
        self.assertEqual(MAIL.letter_file(letter["id"], True, self.mgr, self.db).body, b"RUECKSCHEIN")
        # a file the manager uploaded that HR filed as the sick note: outside HR it does not exist either
        filed = self.blob(b"AU-FROM-MGR", uploaded_by="Mgr")
        self.document(filed, "AU nachgereicht", approval_id=self.sick.id)
        other = self.letter(self.mgr)
        MAIL.dispatch(other["id"], self.mgr, self.db)
        self.assertEqual(code(MAIL.track, other["id"], MAIL.TrackIn(proof_file_id=filed.id), self.mgr, self.db), 404)
        self.assertEqual(code(self.letter, self.mgr, f"file:{filed.id}"), 404)

    def test_rp1_hr_outside_its_scope_gets_404_by_letter_and_by_mail(self):
        self.assertEqual(code(self.letter, self.hr_other, f"document:{self.au.id}"), 404)
        self.assertEqual(code(MAIL._attachment_bytes, self.db, self.hr_other, f"document:{self.au.id}"), 404)
        self.assertEqual(code(self.letter, self.hr, "document:99999"), 404)
        self.assertEqual(MAIL._attachment_bytes(self.db, self.hr, f"document:{self.contract_doc.id}")[1], b"VERTRAG")


# ── R-P2: the roster carries no sick or absence figure outside HR ──────────────────────────────────────────────────────
class RosterSickFigureTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.db = memory_db()
        self.db.add(Warehouse(code="UNA", name="Unna", status="active"))
        self.emp = Employee(emp_no="E1", name="Max", status="active", source_type="own", primary_warehouse="UNA")
        self.db.add(self.emp)
        self.db.flush()
        self.db.add_all([
            EmployeeContract(employee_id=self.emp.id, contract_no="C1", contract_type="unbefristet",
                             start_date=date(2026, 1, 1), hourly_rate=15.0, status="active", vacation_days=26),
            LeaveRecord(employee_id=self.emp.id, leave_type="krank", start_date=date(2026, 3, 2), end_date=date(2026, 3, 4),
                        days=3, status="approved"),
            LeaveRecord(employee_id=self.emp.id, leave_type="unbezahlt", start_date=date(2026, 6, 1), end_date=date(2026, 6, 1),
                        days=1, status="approved")])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_rp2_only_hr_gets_the_sick_days(self):
        """Probe test_roster_sick_count_per_role: after batch 1 mgr / warehouse_manager / fin / wh got absence_days 3.0
        (the sick days alone under another label)."""
        perms = ["hr.roster.read", "employees.read"]
        for role in ("admin", "hr"):
            row = H.roster(status="active", year=2026, user=account(role, role, perms), db=self.db)[0]
            self.assertEqual(row["sick_days"], 3)
            self.assertNotIn("absence_days", row)
        seen = 0
        for role in ("mgr", "warehouse_manager", "team_leader", "fin", "wh", "sup", "regional_manager"):
            rows = H.roster(status="active", year=2026, user=account(role, role, perms, "UNA"), db=self.db)
            for row in rows:
                seen += 1
                self.assertNotIn("sick_days", row, role)
                self.assertNotIn("absence_days", row, role)
                self.assertNotIn("krank", json.dumps(row, default=str).lower(), role)
        self.assertGreaterEqual(seen, 3)   # mgr, fin, wh at least see the person

    def test_rp2_the_page_shows_the_column_only_to_hr(self):
        page = (ROOT / "frontend/src/pages/HRManagement.jsx").read_text(encoding="utf-8")
        self.assertIn("{canHR && <th>病假（今年）</th>}", page)
        self.assertIn("{canHR && <td>{row.sick_days == null", page)
        self.assertNotIn("缺勤（今年）", page)
        self.assertNotIn("absence_days", page)


# ── R-P4: no GVP rule for the grade → the GVP entry grade, and HR is told ────────────────────────────────────────────
class GvpEntryGradeTests(unittest.TestCase):
    DAY = date(2026, 11, 3)

    def setUp(self):
        self.engine, self.db = memory_db()
        for rule in MINIMUM_WAGE_SEED:
            self.db.add(MinimumWageRule(**{k: v for k, v in rule.items() if k not in ("source_url", "verified_on", "notes")}))
        rental = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", roles='["aueg", "rental"]')
        yb = LegalEntity(code="YB", name="Yuan Bo GmbH", roles='["werk"]')
        self.db.add_all([rental, yb])
        self.db.flush()
        self.ids = {}
        for no, grade, ent in (("R1", "EG1", rental), ("R7", "eg7", rental), ("RP", "P1", rental), ("RN", None, rental),
                               ("Y7", "EG7", yb)):
            e = Employee(emp_no=no, name=no, status="active", source_type="own", hourly_rate=14.0, grade=grade, entity_id=ent.id)
            self.db.add(e)
            self.db.flush()
            self.db.add(EmployeeContract(employee_id=e.id, contract_no=f"C-{no}", contract_type="unbefristet",
                                         start_date=date(2026, 1, 1), hourly_rate=14.0, status="active",
                                         employer_entity_id=ent.id))
            self.ids[no] = e.id
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def add_gvp(self):
        self.db.add_all([MinimumWageRule(scope="GVP_EG1", applies_to="aueg", hourly_rate=15.80, effective_from=date(2026, 9, 1)),
                         MinimumWageRule(scope="GVP_EG7", applies_to="aueg", hourly_rate=22.00, effective_from=date(2026, 9, 1))])
        self.db.commit()

    def floor(self, no):
        return minimum_wage_floor(self.db, self.DAY, self.ids[no])

    def test_rp4_unclassified_agency_worker_gets_the_entry_grade(self):
        """Probe: RP (P1) and RN (no grade) got 15.33 while GVP_EG1 = 15.80 was registered."""
        self.add_gvp()
        self.assertEqual(self.floor("R1"), 15.80)
        self.assertEqual(self.floor("R7"), 22.00)   # own grade, never the highest for everyone
        self.assertEqual(self.floor("RP"), 15.80)   # before: 15.33
        self.assertEqual(self.floor("RN"), 15.80)   # before: 15.33
        self.assertLess(self.floor("Y7"), 15.0)     # Yuan Bo (Werkvertrag): MiLoG only
        self.assertLess(minimum_wage_floor(self.db, self.DAY), 15.0)

    def test_rp4_without_gvp_rules_the_lohnuntergrenze_stays(self):
        self.assertEqual(self.floor("RP"), 15.33)
        self.assertEqual(self.floor("R1"), 15.33)
        self.assertFalse(LL.gvp_grade_unmatched(self.db, self.DAY, self.ids["RP"]))

    def test_rp4_wage_policy_impact_lists_the_unmatched_grades(self):
        from backend.services import wage_policy as W
        self.add_gvp()
        settings = {"default_margin": 0.2, "p1_hourly_rate": 20.0, "social_rate": 0.21, "vacation_rate": 0.10, "sick_rate": 0.05}
        with mock.patch.object(W.settings_store, "get_all", return_value=settings):
            r = W.impact(self.db, self.DAY)
        listed = {x["emp_no"]: x for x in r["grade_unmatched"]}
        self.assertEqual(set(listed), {"RP", "RN"})
        self.assertEqual(listed["RP"]["label"], "职级未对应 GVP 等级")
        self.assertEqual(listed["RP"]["floor"], 15.80)
        self.assertEqual(r["open"]["grade_unmatched"], 2)
        hourly = {x["emp_no"]: x for x in r["hourly"]}
        self.assertEqual(hourly["RP"]["new_rate"], 15.80)
        self.assertIn("职级未对应 GVP 等级", hourly["RP"]["basis"])
        self.assertNotIn("职级未对应", hourly["R1"]["basis"])
        self.assertTrue(hourly["RP"]["basis"].startswith("GVP"))   # the notice text still says Tarifentgelt


# ── R-P5: the WMS revoke of a termination survives a restart ─────────────────────────────────────────────────────────
class TerminationRevokeRetryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="p0b2-rp5-")
        self.engine = create_engine(f"sqlite:///{os.path.join(self.dir, 'hr.db')}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()
        self.db.add(Warehouse(code="UNA", name="Unna", status="active"))
        self.user = User(username="leaver", password_hash="x", display_name="Lea", role="worker", is_active=True,
                         account_category="employee")
        self.db.add(self.user)
        self.db.flush()
        self.emp = Employee(emp_no="E1", name="Lea", status="active", source_type="own", primary_warehouse="UNA",
                            user_id=self.user.id, hourly_rate=15.0)
        self.db.add(self.emp)
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.emp.id, contract_no="C1", contract_type="unbefristet",
                                     start_date=date(2026, 1, 1), hourly_rate=15.0, status="active"))
        for n in (1, 2):
            self.db.add(WmsInstance(name=f"WMS {n}", warehouse_code="UNA", base_url=f"https://wms{n}.example",
                                    tenant_slug=f"w{n}", secret_cipher=wms_sso.encrypt_secret("s"), active=True))
        self.db.commit()
        self.calls: list = []

    def tearDown(self):
        for t in threading.enumerate():
            if t.name.startswith("yb-termination-revoke-"):
                t.join(timeout=10)
        self.db.close()
        self.engine.dispose()
        shutil.rmtree(self.dir, ignore_errors=True)

    def revoke(self, ok=True):
        def run(inst, user_id):
            self.calls.append((inst.tenant_slug, user_id))
            return ok if inst.tenant_slug == "w2" else True
        return run

    def approve_past_termination(self, threads=True):
        from backend.services.access import business_date
        mgr = account("mgr", "mgr", MGR_PERMS, "UNA")
        hr = account("hr", "hr", HR_PERMS)
        a = P._request_approval(self.db, self.emp, "termination",
                                {"last_day": (business_date() - timedelta(days=2)).isoformat(),
                                 "termination_type": "aufhebung"}, mgr)
        self.db.commit()
        if threads:
            return P.decide_approval(a.id, P.ApprovalDecisionIn(status="approved", note="ok"), hr, self.db)
        # the process restarts right after the commit: the background thread never runs
        lost = lambda db: db.info.pop(T.PENDING_REVOKES_KEY, None) and []  # noqa: E731
        with mock.patch.object(T, "start_pending_wms_revokes", side_effect=lost):
            return P.decide_approval(a.id, P.ApprovalDecisionIn(status="approved", note="ok"), hr, self.db)

    def markers(self, action):
        with self.Session() as other:   # what a fresh process sees after a restart
            return other.scalars(select(AuditLog).where(AuditLog.action == action)).all()

    def join(self):
        for t in threading.enumerate():
            if t.name.startswith("yb-termination-revoke-"):
                t.join(timeout=10)

    def later(self, minutes):
        return datetime.now(timezone.utc) + timedelta(minutes=minutes)

    def test_rp5_lost_background_revoke_is_redone_by_the_hourly_job(self):
        """Builder's own disclosure (people-10): a restart before the thread finished lost the revoke for good."""
        with mock.patch.object(wms_sso, "revoke", side_effect=self.revoke()):
            r = self.approve_past_termination(threads=False)
            self.assertEqual(r["status"], "executed")
            self.assertEqual(self.calls, [])
            pending = self.markers(T.REVOKE_PENDING)
            self.assertEqual([m.target_id for m in pending], [str(self.user.id)])   # committed with the termination
            self.assertEqual(self.markers(T.REVOKE_DONE), [])
            self.assertEqual(T.retry_pending_wms_revokes(self.db, now=self.later(1)), 0)   # the thread may still be busy
            self.assertEqual(self.calls, [])
            self.assertEqual(T.retry_pending_wms_revokes(self.db, now=self.later(6)), 1)
            self.assertEqual(sorted(self.calls), [("w1", self.user.id), ("w2", self.user.id)])
            self.assertEqual(T.retry_pending_wms_revokes(self.db, now=self.later(70)), 0)   # done once, not every hour
        self.assertEqual([m.target_id for m in self.markers(T.REVOKE_DONE)], [str(pending[0].id)])

    def test_rp5_background_revoke_closes_its_marker(self):
        with mock.patch.object(wms_sso, "revoke", side_effect=self.revoke()):
            self.approve_past_termination()
            self.join()
            self.assertEqual(len(self.calls), 2)
            self.assertEqual(len(self.markers(T.REVOKE_DONE)), 1)
            self.assertEqual(T.retry_pending_wms_revokes(self.db, now=self.later(6)), 0)
        self.assertEqual(len(self.calls), 2)

    def test_rp5_retry_with_an_unreachable_wms_reminds_hr_once(self):
        with mock.patch.object(wms_sso, "revoke", side_effect=self.revoke(ok=False)):
            self.approve_past_termination(threads=False)
            self.assertEqual(T.retry_pending_wms_revokes(self.db, now=self.later(6)), 1)
            self.assertEqual(T.retry_pending_wms_revokes(self.db, now=self.later(70)), 0)
        self.db.expire_all()
        reminders = self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like("WMS 撤销未确认%"))).all()
        self.assertEqual(sorted(m.recipient_role for m in reminders), ["admin", "hr"])
        self.assertIn("WMS 2", reminders[0].body)

    def test_rp5_rehired_person_is_not_revoked_by_an_old_marker(self):
        with mock.patch.object(wms_sso, "revoke", side_effect=self.revoke()):
            self.approve_past_termination(threads=False)
            self.db.expire_all()
            emp = self.db.get(Employee, self.emp.id)
            emp.status, emp.leave_date = "active", None   # re-hired before the hourly job ran
            self.db.commit()
            self.assertEqual(T.retry_pending_wms_revokes(self.db, now=self.later(6)), 1)
        self.assertEqual(self.calls, [])
        self.assertIn("重新在职", self.markers(T.REVOKE_DONE)[0].detail)

    def test_rp5_hourly_termination_writes_and_closes_the_marker(self):
        from backend.services.access import business_date
        self.emp.leave_date = business_date() - timedelta(days=2)
        self.db.commit()
        with mock.patch.object(wms_sso, "revoke", side_effect=self.revoke()):
            self.assertEqual(T.apply_due_terminations(self.db), 1)
            self.assertEqual(len(self.markers(T.REVOKE_PENDING)), 1)
            self.assertEqual(len(self.markers(T.REVOKE_DONE)), 1)
            self.assertEqual(T.retry_pending_wms_revokes(self.db, now=self.later(6)), 0)
        self.assertEqual(len(self.calls), 2)

    def test_rp5_registered_in_the_hourly_jobs(self):
        import inspect
        self.assertIn("retry_pending_wms_revokes", inspect.getsource(T._run_due_jobs))


# ── R-M10 / R-W1 / R-P6: one name for stock everywhere ────────────────────────────────────────────────────────────────
class StockLabelTests(unittest.TestCase):
    def read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_stock_label_is_the_closed_own_warehouse_everywhere(self):
        from backend.models.warehouse import WMS_MODE_LABELS
        rates = self.read("frontend/src/pages/WarehouseRates.jsx")
        self.assertIn(f"['stock', '{WMS_MODE_LABELS['stock']}',", rates)
        self.assertEqual(WMS_MODE_LABELS["stock"], "自营仓（暂不开放）")
        for rel in ("frontend/src/pages/WarehouseRates.jsx", "frontend/src/pages/WarehouseOps.jsx",
                    "wms/ext/hrsync.py", "wms/static/hrsync.js"):
            self.assertNotIn("自营库存", self.read(rel), rel)
        self.assertIn("自营仓（暂不开放）", self.read("frontend/src/pages/WarehouseOps.jsx"))
        self.assertIn('"reason": "自营仓不接 HR 作业"', self.read("wms/ext/hrsync.py"))
        self.assertIn("skipped: '自营仓不接 HR 作业'", self.read("wms/static/hrsync.js"))


# ── 0.18: the documents ───────────────────────────────────────────────────────────────────────────────────────────────
class DocsAlignmentTests(unittest.TestCase):
    PLAN = "docs/实施总计划_打卡人员与WMS.md"

    def read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_018_link_plan_stock_row_seller_billing_and_name_exceptions(self):
        doc = self.read("docs/HR与WMS仓库打通方案.md")
        self.assertIn("| `stock` 自营仓（暂不开放） |", doc)
        self.assertNotIn("自营库存", doc)
        self.assertNotIn("自营仓向货主的收费留在 WMS", doc)
        self.assertNotIn("向卖家收的仓储和操作费", doc)
        self.assertIn("WMS 永远不计费", doc)
        names = next(line for line in doc.splitlines() if "永远看不到工人姓名" in line)
        self.assertIn("Stundennachweis", names)
        self.assertIn("门禁名单", names)
        self.assertIn(self.PLAN, names)

    def test_018_wms_guide_and_working_time_doc(self):
        self.assertNotIn("自营库存", self.read("docs/WMS对接HR说明.md"))
        self.assertIn("自营仓（暂不开放）", self.read("docs/WMS对接HR说明.md"))
        row = next(line for line in self.read("docs/工时记录合规与证据效力.md").splitlines() if line.startswith("| § 17c AÜG"))
        self.assertIn("现在就有记录义务", row)
        self.assertIn("§ 11 Abs. 6", row)
        self.assertIn("工时法", row)
        self.assertIn(self.PLAN, row)

    def test_018_a_b_c_open_with_the_plan(self):
        for rel in ("docs/打卡派工计费与现场管理方案.md", "docs/工号与人员管理底层逻辑.md", "docs/WMS定位_甲方任务前台.md"):
            head = "\n".join(self.read(rel).splitlines()[:8])
            self.assertIn(f"阶段编号和冲突以 `{self.PLAN}` 为准", head, rel)

    def test_018_every_phase0_item_has_an_implementation_status(self):
        """B2-P10: only the structure is checked — each of 0.1, 0.1b, 0.2 … 0.18 has exactly one 「实施状态」 line. What the
        line says is the main session's to keep current (test_p0b2f_misc_lane checks that none is left at 「进行中」).
        A supplement item such as 0.1b is its own block (heading 0.\\d+b?), so its line may be the normal
        「- **实施状态**：」; the older named form 「- **实施状态（0.1b）**：」 still counts, for its own item only."""
        plan = self.read(self.PLAN)
        section = plan[plan.index("### 3.1 阶段 0"):plan.index("### 3.2 阶段 1")]
        blocks = re.split(r"\n(?=#### 0\.\d+b? )", section)[1:]
        self.assertEqual([b.split()[1] for b in blocks], ["0.1", "0.1b"] + [f"0.{n}" for n in range(2, 19)])
        for block in blocks:
            item = block.split()[1]
            lines = re.findall(r"^- \*\*实施状态(?:（([^）]*)）)?\*\*：", block, re.M)
            self.assertEqual(len(lines), 1, block[:20])
            self.assertIn(lines[0], ("", item), block[:20])   # a named line names its own item, never another one


if __name__ == "__main__":
    unittest.main()
