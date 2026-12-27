"""外部顾问与合规: seeded obligations with due dates, completion rolls forward, the primary advisor of a category
answers every obligation of it, questions go to 行政 as a workflow request carrying the advisor's contact."""
import json
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.admin_workspace import AdminWorkflowRequest
from backend.models.compliance import ComplianceObligation
from backend.models.message import SystemMessage
from backend.models.user import User
from backend.routers import compliance_hub as R
from backend.services import compliance_hub as H

TODAY = date(2026, 10, 31)


class ComplianceHubTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        for target in ("backend.routers.compliance_hub.business_date", "backend.services.access.business_date"):
            mock.patch(target, return_value=TODAY).start()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.wh = User(username="wh", password_hash="x", display_name="Lager", role="wh")
        self.db.add_all([self.admin, self.hr, self.wh])
        self.db.commit()
        self.assertEqual(H.seed(self.db, TODAY), len(H.OBLIGATIONS))
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def ob(self, code):
        return self.db.scalar(select(ComplianceObligation).where(ComplianceObligation.code == code))

    def test_seed_once_with_due_dates(self):
        self.assertEqual(H.seed(self.db, TODAY), 0)
        self.assertEqual(self.ob("TAX_PAYROLL_MONTHLY").next_due, date(2026, 11, 10))
        self.assertEqual(self.ob("GVP_MEMBERSHIP").next_due, date(2027, 1, 31))
        self.assertEqual(self.ob("BG_PAYROLL_REPORT").next_due, date(2027, 2, 16))
        self.assertIsNone(self.ob("SAFETY_SPECIALIST").next_due)
        self.assertIsNone(self.ob("AUEG_STATISTICS"))  # the half-yearly statistics duty ended in 2017

    def test_done_rolls_forward_and_needs_evidence(self):
        o = self.ob("TAX_PAYROLL_MONTHLY")
        with self.assertRaises(HTTPException):
            R.mark_done(o.id, R.DoneIn(), self.admin, self.db)
        with self.assertRaises(HTTPException):  # payroll belongs to finance: HR may not tick it off
            R.mark_done(o.id, R.DoneIn(note="x"), self.hr, self.db)
        r = R.mark_done(o.id, R.DoneIn(note="Rückmeldung StB 10/2026", done_on=date(2026, 10, 30)), self.admin, self.db)
        self.assertEqual((r["next_due"], r["status"]), (date(2026, 12, 10), "ok"))
        mgr = User(username="ops", password_hash="x", display_name="Ops", role="mgr")
        R.mark_done(self.ob("RISK_ASSESSMENT").id, R.DoneIn(note="GB Lager W1"), mgr, self.db)  # operations owns it
        with self.assertRaises(HTTPException):
            R.mark_done(self.ob("TAX_VAT_MONTHLY").id, R.DoneIn(note="x"), mgr, self.db)
        once = self.ob("SAFETY_SPECIALIST")
        r = R.mark_done(once.id, R.DoneIn(note="Vertrag mit Sifa-Dienst"), self.admin, self.db)
        self.assertIsNone(r["next_due"])
        self.assertEqual(H.next_after(SimpleOb("yearly", None), date(2026, 3, 15)), date(2027, 3, 15))

    def test_primary_advisor_answers_its_category(self):
        o = self.ob("TAX_VAT_MONTHLY")
        self.assertTrue(R.obligations(None, None, self.admin, self.db)["rows"][0]["advisor"]["missing"] in (True, False))
        cand = R.create_advisor(R.AdvisorIn(category="tax", firm="Steuerkanzlei A", status="quoted",
                                            screening={"clients": {"answer": "12 Zeitarbeitsfirmen", "score": 5},
                                                       "fees": {"answer": "pro Abrechnung", "score": 3}, "bogus": {"score": 5}}),
                                self.admin, self.db)
        self.assertEqual(cand["score"], 4.0)
        self.assertNotIn("bogus", cand["screening"])
        with self.assertRaises(HTTPException):  # only contracted firms can be responsible
            R.set_primary(cand["id"], self.admin, self.db)
        b = R.create_advisor(R.AdvisorIn(category="tax", firm="Steuerkanzlei B", status="contracted", contact_person="Frau B",
                                         phone="0211 1", email="b@stb.de"), self.admin, self.db)
        R.set_primary(b["id"], self.admin, self.db)
        card = R._obl_dict(self.db, o, TODAY)["advisor"]
        self.assertEqual((card["firm"], card["missing"]), ("Steuerkanzlei B", False))
        with self.assertRaises(HTTPException):
            R.create_advisor(R.AdvisorIn(category="tax", firm="Kanzlei X"), self.hr, self.db)  # only 行政 maintains advisors
        self.assertNotIn("fee_note", R.advisors(None, self.hr, self.db)[0])

    def test_question_goes_to_admin_with_the_contact(self):
        from backend.routers.admin_flows import WorkflowTransition, transition_workflow_request
        R.create_advisor(R.AdvisorIn(category="safety", firm="Sifa-Dienst West", status="contracted", phone="0211 2"), self.admin, self.db)
        R.set_primary(1, self.admin, self.db)
        o = self.ob("CONTAINER_GAS")
        r = R.ask(R.AskIn(obligation_id=o.id, title="熏蒸柜怎么开", question="今天到的柜子有熏蒸标签，怎么检测？", priority="high"),
                  self.wh, self.db)
        self.assertEqual(r["advisor"]["firm"], "Sifa-Dienst West")
        req = self.db.get(AdminWorkflowRequest, r["request_id"])
        self.assertEqual((req.request_type, req.current_stage, req.current_owner_role), ("advisor_consultation", "admin_processing", "admin"))
        self.assertEqual(json.loads(req.details_json)["advisor"]["phone"], "0211 2")
        self.assertTrue(self.db.scalar(select(SystemMessage.id).where(SystemMessage.recipient_role == "admin")))
        done = transition_workflow_request(req.id, WorkflowTransition(action="complete", note="Sifa: Freimessung, 30 min lüften"),
                                           self.admin, self.db)
        self.assertEqual(done["status"], "completed")
        answer = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "wh"))
        self.assertIn("Freimessung", answer.body)  # the person who asked gets the answer
        with self.assertRaises(HTTPException):
            R.ask(R.AskIn(category="unknown", title="xx", question="yy"), self.hr, self.db)

    def test_question_handed_to_named_admins_only(self):
        adm2 = User(username="adm2", password_hash="x", display_name="行政二", role="admin")
        self.db.add(adm2)
        self.db.commit()
        with self.assertRaises(HTTPException) as wrong:  # only 行政 accounts can be picked
            R.ask(R.AskIn(category="tax", title="xx", question="yy", handlers=["hr"]), self.wh, self.db)
        self.assertEqual(wrong.exception.status_code, 422)
        before = self.db.scalar(select(func.count(SystemMessage.id)))
        r = R.ask(R.AskIn(category="tax", title="增值税申报", question="这个月要不要申报？", handlers=["adm2"]), self.hr, self.db)
        req = self.db.get(AdminWorkflowRequest, r["request_id"])
        self.assertEqual((req.handlers_json, req.current_owner_username, req.current_owner_role), ('["adm2"]', "adm2", "admin"))
        self.assertEqual(self.db.scalar(select(func.count(SystemMessage.id))) - before, 1)
        msg = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "adm2"))
        self.assertIn("外部顾问咨询", msg.subject)
        self.assertIsNone(self.db.scalar(select(SystemMessage).where(SystemMessage.recipient_role == "admin")))
        # the other 行政 account may look but not act; the named one completes it
        from backend.routers.admin_flows import WorkflowTransition, get_workflow_request, transition_workflow_request
        self.assertEqual(get_workflow_request(req.id, self.admin, self.db)["allowed_actions"], [])
        self.assertEqual(get_workflow_request(req.id, adm2, self.db)["allowed_actions"], ["complete", "return"])
        with self.assertRaises(HTTPException):
            transition_workflow_request(req.id, WorkflowTransition(action="complete", note="x"), self.admin, self.db)
        done = transition_workflow_request(req.id, WorkflowTransition(action="complete", note="StB: 按月申报"), adm2, self.db)
        self.assertEqual((done["status"], done["handlers"]), ("completed", []))

    def test_reminders_once_per_milestone(self):
        o = self.ob("TAX_VAT_MONTHLY")
        o.next_due = date(2026, 11, 5)  # 5 days left
        self.db.commit()
        before = self.db.scalar(select(func.count(SystemMessage.id)))
        sent = H.remind_due(self.db)
        self.assertGreaterEqual(sent, 2)  # finance + 行政 for this item
        self.assertEqual(H.remind_due(self.db), 0)
        self.assertGreater(self.db.scalar(select(func.count(SystemMessage.id))), before)

    def test_not_applicable_needs_a_reason(self):
        o = self.ob("AUEG_PERMIT")
        with self.assertRaises(HTTPException):
            R.update_obligation(o.id, R.ObligationUpdate(status="na"), self.admin, self.db)
        r = R.update_obligation(o.id, R.ObligationUpdate(status="na", na_reason="kein AÜG-Geschäft"), self.admin, self.db)
        self.assertEqual(r["status"], "na")


class PlaybookTests(ComplianceHubTests):
    def test_playbooks_carry_live_contacts_and_report_to_admin(self):
        rows = R.playbooks(self.admin, self.db)
        self.assertEqual({p["key"] for p in rows}, {"late_receivables_tax", "fks_inspection", "drv_audit", "tax_audit", "accident",
                                                    "strike", "late_wages", "extra_workload", "claims", "pregnancy", "data_breach"})
        fks = next(p for p in rows if p["key"] == "fks_inspection")
        self.assertTrue(all(c["missing"] for c in fks["contacts"]))  # nobody appointed yet
        a = R.create_advisor(R.AdvisorIn(category="labor_law", firm="Kanzlei Arbeitsrecht", status="contracted", phone="0211 3"),
                             self.admin, self.db)
        R.set_primary(a["id"], self.admin, self.db)
        fks = next(p for p in R.playbooks(self.wh, self.db) if p["key"] == "fks_inspection")
        self.assertEqual(next(c for c in fks["contacts"] if c["category"] == "labor_law")["phone"], "0211 3")
        r = R.ask(R.AskIn(playbook="fks_inspection", category="labor_law", title="Zoll im Lager W1", question="4 Beamte, prüfen Ausweise",
                          priority="urgent"), self.wh, self.db)
        req = self.db.get(AdminWorkflowRequest, r["request_id"])
        self.assertEqual((req.priority, r["advisor"]["firm"]), ("urgent", "Kanzlei Arbeitsrecht"))
        self.assertTrue(req.summary.startswith("【应急流程：海关反黑工（FKS）检查】"))
        with self.assertRaises(HTTPException):
            R.ask(R.AskIn(playbook="nope", category="tax", title="xx", question="yy"), self.wh, self.db)


class SimpleOb:
    def __init__(self, frequency, next_due):
        self.frequency, self.next_due = frequency, next_due


if __name__ == "__main__":
    unittest.main()
