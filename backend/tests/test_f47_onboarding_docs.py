"""F-47 (owner, 2026-11-20: 「入职前文件提交阶段也要有个自动工作流一步一步跟着走」): the list goes out with the hire and asks
only for what the roster lacks; the person hands the items in, HR accepts them into the roster and the personnel file or
sends them back with the reason; the hourly job reminds by the dates, brings waiting items up with HR and tells HR and
the site when it is late; a complete case records the two onboarding tasks that mean this check. Only HR sees values and
files; a cancelled case keeps nothing."""
import asyncio
import io
import json
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.dispatch import TalentPool
from backend.models.employee import Employee
from backend.models.hr_management import EmployeeOnboardingTask
from backend.models.message import SystemMessage
from backend.models.onboarding_docs import OnboardingCase, OnboardingEvent, OnboardingItem
from backend.models.personnel import EmployeeDocument, FileBlob
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import hr_management as H
from backend.routers import onboarding_docs as R
from backend.routers import personnel as PR
from backend.services import automation
from backend.services import onboarding_docs as flow
from backend.services.hr_management import ensure_onboarding_tasks
from backend.services.hr_readiness import employee_assignment_readiness

DAY = date(2026, 11, 20)
START = date(2026, 12, 1)
DUE = date(2026, 11, 28)                     # three days before the first day
TAX, IBAN, SOCIAL = "86095742719", "DE89370400440532013000", "65170839J008"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class OnboardingDocsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False)()
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                           is_active=True, account_category="employee", **kw)
        self.hr, self.lead = mk("hrone", "hr"), mk("lead1", "warehouse_manager", bound_warehouse="WH1")
        self.eva_user, self.omar_user = mk("eva", "worker", lang="de"), mk("omar", "worker", lang="ar")
        self.db.add_all([self.hr, self.lead, self.eva_user, self.omar_user, Warehouse(code="WH1", name="One", status="active")])
        self.db.flush()
        self.eva = Employee(emp_no="YB-1", name="Eva", source_type="own", status="active", user_id=self.eva_user.id,
                            primary_warehouse="WH1", join_date=START, birth_date=date(1995, 4, 2), address="Hauptstr. 1, 45127 Essen")
        self.omar = Employee(emp_no="YB-2", name="Omar", source_type="own", status="active", user_id=self.omar_user.id,
                             primary_warehouse="WH1", join_date=START)
        self.db.add_all([self.eva, self.omar])
        self.db.flush()
        ensure_onboarding_tasks(self.db, self.eva, "HR")
        self.db.commit()
        self.patches = [mock.patch("backend.services.access.business_date", return_value=DAY),
                        mock.patch.object(flow, "business_date", return_value=DAY),
                        mock.patch.object(R, "business_date", return_value=DAY)]
        for patch in self.patches:
            patch.start()
        self.case = flow.open_case(self.db, self.eva, "Hrone")
        self.db.commit()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.db.close()
        self.engine.dispose()

    # helpers
    def item(self, code, case=None):
        return self.db.scalar(select(OnboardingItem).where(OnboardingItem.case_id == (case or self.case).id, OnboardingItem.code == code))

    def mail(self, recipient=None, role=None):
        stmt = select(SystemMessage).order_by(SystemMessage.id)
        stmt = stmt.where(SystemMessage.recipient == recipient) if recipient else stmt.where(SystemMessage.recipient_role == role)
        return self.db.scalars(stmt).all()

    def hand_in(self, code, values, remark=None, user=None):
        return R.submit_mine(code, R.SubmitIn(values=values, remark=remark), user or self.eva_user, self.db)

    def upload(self, code, user=None, name="foto.png", data=PNG):
        return asyncio.run(R.upload_mine(code, [UploadFile(io.BytesIO(data), filename=name)], user or self.eva_user, self.db))

    def accept(self, code, **body):
        return R.accept_item(self.case.id, code, R.AcceptIn(**body), self.hr, self.db)

    def refused(self, call, status, text=None):
        with self.assertRaises(HTTPException) as caught:
            call()
        self.db.rollback()
        self.assertEqual(caught.exception.status_code, status, caught.exception.detail)
        if text:
            self.assertIn(text, str(caught.exception.detail))

    def everything(self):
        self.hand_in("identity", {"id_number": "l01x 00t47", "id_valid_until": "2031-05-01"})
        self.hand_in("permit", {"permit_type": "not_required"})
        self.hand_in("tax", {"tax_id": "86 095 742 719", "tax_class": 1})
        self.hand_in("social", {"social_security_no": "65 170839 j 008"})
        self.hand_in("health", {"health_insurance": "AOK Rheinland"})
        self.hand_in("bank", {"iban": "de89 3704 0044 0532 0130 00"})
        for code in ("identity", "permit", "tax", "social", "health", "bank"):
            self.accept(code)

    # ── 1 清单 ──
    def test_the_list_asks_only_for_what_the_roster_lacks_and_tells_the_person_in_their_language(self):
        self.assertEqual((self.case.status, self.case.due_date), ("collecting", DUE))
        self.assertEqual((self.item("personal").status, self.item("personal").checked_by), ("accepted", "花名册已有"))
        self.assertEqual({code: self.item(code).status for code in ("identity", "permit", "tax", "social", "health", "bank", "certificates")},
                         dict.fromkeys(("identity", "permit", "tax", "social", "health", "bank", "certificates"), "pending"))
        note = self.mail("eva")[0]
        self.assertEqual(note.subject, "Bitte Einstellungsunterlagen bis 28.11. einreichen")
        self.assertIn("6 Punkte: Ausweis / Reisepass, Aufenthalts- / Arbeitserlaubnis, Steuer-ID", note.body)
        self.assertNotIn("Qualifikationsnachweise", note.body)                       # optional: not counted as owed
        mine = R.mine(self.eva_user, self.db)
        self.assertEqual((mine["case"]["status"], mine["case"]["progress"]["missing"], mine["case"]["progress"]["done"]), ("collecting", 6, 1))
        self.assertIsNone(next(i for i in mine["items"] if i["code"] == "personal")["values"])
        self.assertIs(flow.open_case(self.db, self.eva, "Hrone"), self.case)         # asked once
        self.assertEqual(len(self.mail("eva")), 1)
        # starts three days out at the earliest; a supplier's person is not asked; nobody without a login is left alone
        late = Employee(emp_no="YB-3", name="Kim", source_type="own", status="active", join_date=DAY + timedelta(days=1))
        theirs = Employee(emp_no="S-1", name="Ext", source_type="supplier", status="active", join_date=START)
        self.db.add_all([late, theirs])
        self.db.flush()
        self.assertEqual(flow.open_case(self.db, late, "Hrone").due_date, DAY + timedelta(days=3))
        self.assertIsNone(flow.open_case(self.db, theirs, "Hrone"))
        self.assertIn("要代交", self.mail(role="hr")[-1].subject)
        self.assertEqual(R.mine(self.hr, self.db), {"case": None, "items": []})       # an account without a record

    # ── 2 提交 / 3 核对 ──
    def test_the_person_hands_in_and_hr_accepts_into_the_roster_and_the_personnel_file(self):
        self.upload("identity")
        out = self.hand_in("identity", {"id_number": "l01x 00t47", "id_valid_until": "2031-05-01"}, remark="Reisepass")
        mine = next(i for i in out["items"] if i["code"] == "identity")
        self.assertEqual((mine["status"], mine["values"], len(mine["files"])), ("submitted", {"id_number": "L01X00T47", "id_valid_until": "2031-05-01"}, 1))
        self.hand_in("tax", {"tax_id": "86 095 742 719", "tax_class": 1})
        self.assertEqual(self.db.get(OnboardingCase, self.case.id).status, "checking")
        told = self.mail(role="hr")
        self.assertEqual((len(told), told[0].subject), (1, "入职材料待核对：Eva（YB-1）"))     # once a day, however many items
        self.assertIsNone(self.eva.id_number)                                            # nothing in the roster before the check
        detail = self.accept("identity")
        self.assertEqual((self.eva.id_number, self.eva.id_valid_until), ("L01X00T47", date(2031, 5, 1)))
        doc = self.db.scalar(select(EmployeeDocument).where(EmployeeDocument.employee_id == self.eva.id))
        self.assertEqual((doc.category, doc.title, doc.valid_until, doc.uploaded_by), ("id_doc", "身份证件", date(2031, 5, 1), "Eva"))
        row = self.item("identity")
        self.assertEqual((row.status, row.data, row.file_ids, row.remark, row.checked_by), ("accepted", None, None, None, "Hrone"))
        self.assertEqual(next(i for i in detail["items"] if i["code"] == "identity")["values"], {})   # nothing kept with the case
        audit = self.db.scalar(select(AuditLog).where(AuditLog.action == "employee.onboarding_docs"))
        self.assertEqual((audit.username, audit.target_id), ("hrone", str(self.eva.id)))
        self.accept("tax", values={"tax_class": "3"})                                    # HR corrects what was typed
        self.assertEqual((self.eva.tax_id, self.eva.tax_class), (TAX, "3"))
        self.refused(lambda: self.hand_in("tax", {"tax_id": TAX}), 409, "已经办完")
        self.refused(lambda: self.accept("bank"), 409, "本人还没提交")
        self.accept("bank", values={"iban": IBAN, "account_holder": "Eva Muster"})        # HR enters it for the person
        self.assertEqual((self.eva.iban, self.eva.account_holder), (IBAN, "Eva Muster"))
        kinds = [e.kind for e in self.db.scalars(select(OnboardingEvent).where(OnboardingEvent.case_id == self.case.id).order_by(OnboardingEvent.id))]
        self.assertEqual(kinds, ["opened", "invited", "files_added", "submitted", "submitted", "accepted", "accepted", "accepted"])

    def test_a_wrong_number_is_refused_with_what_is_wrong(self):
        self.refused(lambda: self.hand_in("tax", {"tax_id": "86095742718"}), 400, "税号")
        self.refused(lambda: self.hand_in("bank", {"iban": "DE89370400440532013001"}), 400, "IBAN")
        self.refused(lambda: self.hand_in("social", {"social_security_no": "12345"}), 400, "社保号")
        self.refused(lambda: self.hand_in("personal", {"birth_date": "2020-01-01", "address": "Hauptstr. 1"}), 409)   # in the roster already
        self.refused(lambda: self.hand_in("identity", {"id_number": "L01X00T47"}), 400, "证件有效期")
        self.refused(lambda: self.hand_in("identity", {"id_number": "L01X00T47", "id_valid_until": "31.05.2031"}), 400, "不是有效的日期")
        self.refused(lambda: self.hand_in("tax", {"tax_class": "9"}), 400, "税级")
        self.refused(lambda: self.hand_in("certificates", {}), 400, "请先上传文件")
        self.refused(lambda: self.hand_in("nothing", {}), 404)
        self.refused(lambda: self.hand_in("social", {}), 400, "请在备注里说明")
        # someone in a first job has no number yet: handed in with a note, and HR decides
        self.hand_in("social", {}, remark="erste Beschäftigung, noch keine Nummer")
        self.assertEqual(self.item("social").status, "submitted")
        self.refused(lambda: self.accept("social"), 400, "还没填")                        # HR cannot accept an empty number
        R.item_not_applicable(self.case.id, "social", R.NoteIn(note="首次就业，工资办公室代为申请"), self.hr, self.db)
        self.assertEqual((self.item("social").status, self.eva.social_security_no), ("not_applicable", None))

    def test_an_item_sent_back_is_told_with_the_reason_and_comes_in_again(self):
        self.hand_in("health", {"health_insurance": "AOK"})
        self.refused(lambda: R.return_item(self.case.id, "health", R.NoteIn(note="?"), self.hr, self.db), 400)
        R.return_item(self.case.id, "health", R.NoteIn(note="请写全称，并上传会员证明"), self.hr, self.db)
        self.assertEqual((self.item("health").status, self.db.get(OnboardingCase, self.case.id).status), ("returned", "collecting"))
        note = self.mail("eva")[-1]
        self.assertEqual((note.subject, note.priority), ("Einstellungsunterlage zurückgegeben: Krankenversicherung", "high"))
        self.assertIn("请写全称，并上传会员证明", note.body)
        mine = next(i for i in R.mine(self.eva_user, self.db)["items"] if i["code"] == "health")
        self.assertEqual((mine["status"], mine["return_reason"], mine["values"]), ("returned", "请写全称，并上传会员证明", {"health_insurance": "AOK"}))
        self.upload("health", name="mitglied.pdf", data=b"%PDF-1.4 membership")
        self.hand_in("health", {"health_insurance": "AOK Rheinland/Hamburg"})
        self.accept("health")
        doc = self.db.scalar(select(EmployeeDocument).where(EmployeeDocument.category == "other"))
        self.assertEqual((self.eva.health_insurance, doc.title), ("AOK Rheinland/Hamburg", "医疗保险"))

    def test_a_permit_needs_a_copy_unless_none_is_required(self):
        self.refused(lambda: self.hand_in("permit", {"permit_type": "residence_permit"}), 400, "有效期")
        self.refused(lambda: self.hand_in("permit", {"permit_type": "residence_permit", "permit_valid_until": "2027-06-30"}), 400, "请上传许可的照片")
        self.refused(lambda: self.upload("permit", name="notes.docx", data=b"PK\x03\x04 doc"), 400, "照片或 PDF")
        self.refused(lambda: self.upload("tax"), 400, "不需要上传文件")
        for page in range(3):
            self.upload("permit", data=PNG + bytes([page]))
        self.refused(lambda: self.upload("permit"), 400, "最多 3 个文件")
        first = json.loads(self.item("permit").file_ids)[0]
        R.remove_mine("permit", first, self.eva_user, self.db)
        self.assertIsNone(self.db.get(FileBlob, first))
        self.hand_in("permit", {"permit_type": "residence_permit", "permit_number": "Y0X1", "permit_valid_until": "2027-06-30"})
        self.refused(lambda: self.accept("permit", work_allowed="restricted"), 400, "附加条件")
        self.accept("permit", work_allowed="restricted", restriction="nur bei Yuan Bo GmbH")
        self.assertEqual((self.eva.permit_type, self.eva.permit_number, self.eva.permit_valid_until, self.eva.permit_work_allowed,
                          self.eva.permit_restriction), ("residence_permit", "Y0X1", date(2027, 6, 30), "restricted", "nur bei Yuan Bo GmbH"))
        docs = self.db.scalars(select(EmployeeDocument).where(EmployeeDocument.category == "work_permit").order_by(EmployeeDocument.id)).all()
        self.assertEqual([(d.title, d.valid_until) for d in docs], [("居留 / 工作许可 1", date(2027, 6, 30)), ("居留 / 工作许可 2", date(2027, 6, 30))])
        # an EU citizen: nothing to copy, and the roster says so
        omar = flow.open_case(self.db, self.omar, "Hrone")
        self.db.commit()
        R.submit_mine("permit", R.SubmitIn(values={"permit_type": "not_required", "permit_number": "x"}), self.omar_user, self.db)
        R.accept_item(omar.id, "permit", R.AcceptIn(), self.hr, self.db)
        self.assertEqual((self.omar.permit_type, self.omar.permit_number, self.omar.permit_work_allowed), ("not_required", None, None))

    # ── 5 完成 ──
    def test_a_complete_case_records_the_two_onboarding_tasks_and_tells_the_person(self):
        before = employee_assignment_readiness(self.db, self.eva.id, START)["blockers"]
        self.assertIn("工作资格与证件尚未核验", before)
        self.assertIn("入职任务未完成：工资与结算资料核对", before)
        self.everything()
        case = self.db.get(OnboardingCase, self.case.id)
        self.assertEqual((case.status, case.completed_at is not None), ("complete", True))
        tasks = {t.task_code: t for t in self.db.scalars(select(EmployeeOnboardingTask).where(EmployeeOnboardingTask.employee_id == self.eva.id))}
        for code in ("work_authorization", "payroll_setup"):
            self.assertEqual((tasks[code].status, tasks[code].completed_by, tasks[code].notes), ("completed", "Hrone", "入职材料逐项核对通过（自动记录）"))
        self.assertEqual(tasks["workplace_safety"].status, "pending")                    # the site's tasks are not touched
        after = employee_assignment_readiness(self.db, self.eva.id, START)["blockers"]
        self.assertNotIn("工作资格与证件尚未核验", after)
        self.assertFalse([b for b in after if "工资与结算资料核对" in b or "工作许可" in b])
        self.assertEqual((self.eva.social_security_no, self.eva.iban, self.eva.permit_type), (SOCIAL, IBAN, "not_required"))
        self.assertEqual(self.mail("eva")[-1].subject, "Einstellungsunterlagen vollständig")
        self.assertEqual(R.mine(self.eva_user, self.db)["case"]["status"], "complete")
        # a certificate handed in later goes to HR again, and the case is complete once it is filed
        self.upload("certificates", name="stapler.pdf", data=b"%PDF-1.4 Staplerschein")
        self.hand_in("certificates", {})
        self.assertEqual(self.db.get(OnboardingCase, self.case.id).status, "checking")
        self.accept("certificates")
        self.assertEqual(self.db.get(OnboardingCase, self.case.id).status, "complete")
        self.assertTrue(self.db.scalar(select(EmployeeDocument).where(EmployeeDocument.category == "certificate")).title.endswith(".pdf"))

    # ── 4 跟进 ──
    def test_the_follow_up_reminds_by_the_dates_brings_waiting_items_up_and_tells_hr_when_it_is_late(self):
        step = lambda day, hour=9: flow.follow_up(self.db, today=day, hour=hour)
        self.assertEqual(step(DUE - timedelta(days=4)), 0)                               # not a reminder day
        self.assertEqual(step(DUE - timedelta(days=3), hour=6), 0)                       # nothing before 08:00
        self.assertEqual(step(DUE - timedelta(days=3)), 1)
        self.assertEqual(step(DUE - timedelta(days=3)), 0)                               # once a day
        note = self.mail("eva")[-1]
        self.assertEqual(note.subject, "Es fehlen noch 6 Einstellungsunterlagen (bis 28.11.)")
        self.assertEqual([step(DUE - timedelta(days=n)) for n in (2, 1, 0)], [0, 1, 1])
        self.assertEqual(flow.case_view(self.db, self.case, self.eva, DUE)["next_reminder"], (DUE + timedelta(days=2)).isoformat())
        # the day after: HR and the site manager are told once, the person every second day, five times
        self.assertEqual(step(DUE + timedelta(days=1)), 1)
        late = self.mail(role="hr")[-1]
        self.assertEqual((late.subject, late.priority), ("入职材料没交齐（已过期 1 天）：Eva（YB-1）", "urgent"))
        self.assertIn("还差 6 项：身份证件、居留 / 工作许可、税号、社保号、医疗保险、工资账户", late.body)
        self.assertEqual(self.mail("lead1")[-1].subject, late.subject)
        # the eve of the first day brings it up with HR and the site once more; the person every second day, five times
        self.assertEqual(step(DUE + timedelta(days=2)), 2)
        self.assertEqual(self.mail(role="hr")[-1].subject, "入职材料没交齐（明天入职）：Eva（YB-1）")
        self.assertEqual(len([m for m in self.mail("lead1") if "没交齐" in m.subject]), 2)
        self.assertEqual([step(DUE + timedelta(days=n)) for n in range(3, 12)], [0, 1, 0, 1, 0, 1, 0, 1, 0])
        self.assertEqual(self.mail("eva")[-1].subject, "Einstellungsunterlagen seit 10 Tagen überfällig, 6 fehlen noch")
        self.assertEqual(step(DUE + timedelta(days=12)), 0)                              # through: HR has it
        case = self.db.get(OnboardingCase, self.case.id)
        self.assertEqual(case.reminders_sent, 8)
        self.assertIsNone(flow.case_view(self.db, case, self.eva, DUE + timedelta(days=12))["next_reminder"])
        # an item waiting two days for HR's check
        self.hand_in("health", {"health_insurance": "AOK"})
        row = self.item("health")
        row.submitted_at = flow.utcnow() - timedelta(days=2, hours=1)
        self.db.commit()
        told = len(self.mail(role="hr"))
        self.assertEqual(step(START + timedelta(days=20)), 1)
        self.assertEqual(self.mail(role="hr")[-1].subject, "入职材料等核对已超过 2 天：Eva（YB-1）")
        self.assertEqual((step(START + timedelta(days=20)), len(self.mail(role="hr"))), (0, told + 1))
        # a reminder by hand counts, and is refused when nothing is owed
        R.remind_now(self.case.id, self.hr, self.db)
        self.assertEqual(self.db.get(OnboardingCase, self.case.id).reminders_sent, 9)

    def test_a_case_is_cancelled_when_the_person_leaves_and_nothing_unchecked_is_kept(self):
        self.upload("identity")
        self.hand_in("identity", {"id_number": "L01X00T47", "id_valid_until": "2031-05-01"})
        self.hand_in("tax", {"tax_id": TAX})
        self.accept("tax")
        blob_id = json.loads(self.item("identity").file_ids)[0]
        self.eva.status = "terminated"
        self.db.commit()
        self.assertEqual(flow.follow_up(self.db, today=DAY + timedelta(days=1), hour=9), 1)
        case = self.db.get(OnboardingCase, self.case.id)
        self.assertEqual((case.status, case.closed_reason), ("cancelled", "已离职、停用或转为供应商员工"))
        row = self.item("identity")
        self.assertEqual((row.status, row.data, row.file_ids, self.db.get(FileBlob, blob_id)), ("pending", None, None, None))
        self.assertEqual(self.eva.tax_id, TAX)                                           # what HR had checked stays in the roster
        self.eva.status = "active"
        self.db.commit()
        self.assertEqual(R.mine(self.eva_user, self.db), {"case": None, "items": []})
        self.refused(lambda: self.hand_in("bank", {"iban": IBAN}), 404)
        # HR starts it again: only what is still missing is asked for
        again = R.start_case(R.StartIn(employee_id=self.eva.id), self.hr, self.db)
        self.assertEqual((again["status"], again["progress"]["missing"], self.item("tax").status), ("collecting", 5, "accepted"))

    def test_the_case_ends_with_the_employment_and_not_an_hour_later(self):
        """Patrol 2026-11-20: after a termination had taken effect HR's list still showed the person as 进行中 with the
        hint to hand in for them, until the hourly step ran (and never before 8 o'clock)."""
        from backend.services.terminations import end_employment
        self.hand_in("tax", {"tax_id": TAX})
        self.eva.leave_date = DAY
        with mock.patch("backend.routers.staffing.end_placements_at_leave", return_value=[]):
            end_employment(self.db, self.eva, commit=False, revoke_wms="after_commit")
        self.db.commit()
        case = self.db.get(OnboardingCase, self.case.id)
        self.assertEqual((self.eva.status, case.status, case.closed_reason), ("inactive", "cancelled", "已离职、停用或转为供应商员工"))
        self.assertEqual((self.item("tax").status, self.item("tax").data), ("pending", None))     # nothing unchecked is kept
        # set inactive in the roster instead (no termination): gone from HR's list at the next look, at any hour
        omar_case = flow.open_case(self.db, self.omar, "Hrone")
        self.db.commit()
        self.omar.status = "inactive"
        self.db.commit()
        with mock.patch.object(R, "business_date", return_value=DAY):
            listed = R.list_cases(0, self.hr, self.db)
        self.assertEqual([row["employee"]["name"] for row in listed["items"]], [])
        self.assertEqual(self.db.get(OnboardingCase, omar_case.id).status, "cancelled")
        # and the hourly step closes at night too; it only does not write to anybody then
        self.omar.status = "active"
        again = flow.open_case(self.db, self.omar, "Hrone", restart=True)
        self.omar.source_type = "supplier"
        self.db.commit()
        self.assertEqual(flow.follow_up(self.db, today=DAY, hour=3), 1)
        self.assertEqual(self.db.get(OnboardingCase, again.id).status, "cancelled")

    # ── who sees what ──
    def test_only_hr_reads_values_and_files_and_the_site_sees_the_progress(self):
        self.upload("identity")
        self.hand_in("identity", {"id_number": "L01X00T47", "id_valid_until": "2031-05-01"})
        blob_id = json.loads(self.item("identity").file_ids)[0]
        for stranger in (self.lead, self.omar_user):
            self.refused(lambda: R.case_detail(self.case.id, stranger, self.db), 403)
            self.refused(lambda: R.list_cases(0, stranger, self.db), 403)
            self.refused(lambda: R.case_file(self.case.id, blob_id, stranger, self.db), 403)
            self.refused(lambda: R.accept_item(self.case.id, "identity", R.AcceptIn(), stranger, self.db), 403)
        self.refused(lambda: R.my_file(blob_id, self.omar_user, self.db), 404)            # another person's upload
        self.assertEqual(R.my_file(blob_id, self.eva_user, self.db).body, PNG)
        self.assertEqual(R.case_file(self.case.id, blob_id, self.hr, self.db).body, PNG)
        detail = R.case_detail(self.case.id, self.hr, self.db)
        self.assertEqual(next(i for i in detail["items"] if i["code"] == "identity")["values"]["id_number"], "L01X00T47")
        listed = R.list_cases(0, self.hr, self.db)
        self.assertEqual((listed["summary"], [r["name"] for r in listed["items"]]), ({"open": 1, "to_check": 1, "overdue": 0}, ["Eva"]))
        self.assertNotIn("values", json.dumps(listed["items"]))                           # the list carries no data
        self.assertEqual([c["name"] for c in R.candidates("", self.hr, self.db)], ["Omar"])
        board = H.prestart_overview(0, self.lead, self.db)
        mine = next(r for r in board["items"] if r["employee_id"] == self.eva.id)["documents"]
        self.assertEqual((mine["status"], mine["required"], mine["done"], mine["waiting"], mine["missing"]), ("checking", 7, 1, 1, 5))
        self.refused(lambda: R.cancel_case(self.case.id, R.NoteIn(note="x"), self.hr, self.db), 400)
        R.cancel_case(self.case.id, R.NoteIn(note="录错了人"), self.hr, self.db)
        self.assertIsNone(self.db.get(FileBlob, blob_id))

    # ── handed in for the person (owner, 2026-11-20: 「可以由用人仓库的驻仓或者人事专员提交」) ──
    def test_the_site_manager_or_hr_hands_in_for_the_person_and_does_not_get_it_back(self):
        put = lambda code, values, user, remark=None: R.submit_for_person(self.eva.id, code, R.SubmitIn(values=values, remark=remark), user, self.db)
        add = lambda code, user: asyncio.run(R.upload_for(self.eva.id, code, [UploadFile(io.BytesIO(PNG), filename="ausweis.png")], user, self.db))
        seen = R.for_person(self.eva.id, self.lead, self.db)
        self.assertEqual((seen["employee"]["name"], seen["case"]["progress"]["missing"]), ("Eva", 6))
        add("identity", self.lead)
        out = put("identity", {"id_number": "L01X00T47", "id_valid_until": "2031-05-01"}, self.lead)
        mine = next(i for i in out["items"] if i["code"] == "identity")
        self.assertEqual((mine["status"], mine["values"], mine["submitted_by"], [f["name"].endswith(".png") for f in mine["files"]]),
                         ("submitted", None, "Lead1", [True]))                       # typed, not shown again
        self.assertNotIn("L01X00T47", json.dumps(out))
        self.assertEqual((self.db.get(OnboardingCase, self.case.id).status, self.eva.id_number), ("checking", None))
        told = self.mail(role="hr")[-1]
        self.assertEqual(told.subject, "入职材料待核对：Eva（YB-1）")
        self.assertIn("Lead1 替 Eva（YB-1） 交了入职材料", told.body)
        events = [(e.kind, e.actor) for e in self.db.scalars(select(OnboardingEvent).where(OnboardingEvent.case_id == self.case.id).order_by(OnboardingEvent.id))]
        self.assertEqual(events[-1], ("handed_in", "Lead1"))
        # the wrong number is refused for the site manager as for the person
        self.refused(lambda: put("bank", {"iban": "DE89370400440532013001"}, self.lead), 400, "IBAN")
        # HR checks what the site handed in; the copy is filed under the name of who brought it in
        self.accept("identity")
        doc = self.db.scalar(select(EmployeeDocument).where(EmployeeDocument.category == "id_doc"))
        self.assertEqual((self.eva.id_number, doc.uploaded_by), ("L01X00T47", "Lead1"))
        self.refused(lambda: put("identity", {"id_number": "X1234567", "id_valid_until": "2031-05-01"}, self.lead), 409, "已经办完")
        # what the person handed in is not changed by somebody else unseen; their own entry they may correct
        self.hand_in("tax", {"tax_id": TAX})
        self.refused(lambda: put("tax", {"tax_id": "47036892816"}, self.lead), 409, "已经有人交了")
        self.upload("health")
        self.hand_in("health", {"health_insurance": "AOK"})
        self.refused(lambda: add("health", self.lead), 409, "已经有人交了")
        put("bank", {"iban": IBAN}, self.lead)
        put("bank", {"iban": IBAN, "account_holder": "Eva Muster"}, self.lead)
        self.assertEqual(json.loads(self.item("bank").data)["account_holder"], "Eva Muster")
        # the dialog offers 重新填 only where the server will take it: on what this reader handed in (patrol 2026-11-20)
        flags = lambda user: {i["code"]: i["mine"] for i in R.for_person(self.eva.id, user, self.db)["items"] if i["status"] == "submitted"}
        self.assertEqual(flags(self.lead), {"tax": False, "health": False, "bank": True})
        self.assertEqual(flags(self.hr), {"tax": False, "health": False, "bank": False})
        # HR may hand in without accepting (a second pair of eyes checks it)
        put("social", {"social_security_no": SOCIAL}, self.hr)
        self.assertEqual((self.item("social").status, self.item("social").submitted_by, self.eva.social_security_no), ("submitted", "Hrone", None))
        # only the manager of the person's site, never the person's colleagues or another site
        elsewhere = User(username="lead2", password_hash="x", display_name="Lead2", role="warehouse_manager", is_active=True,
                         account_category="employee", bound_warehouse="WH2")
        leader = User(username="tl1", password_hash="x", display_name="Tl1", role="team_leader", is_active=True, account_category="employee",
                      bound_warehouse="WH1")
        self.db.add_all([elsewhere, leader, Warehouse(code="WH2", name="Two", status="active")])
        self.db.commit()
        self.refused(lambda: R.for_person(self.eva.id, elsewhere, self.db), 404)
        self.refused(lambda: put("permit", {"permit_type": "not_required"}, elsewhere), 404)
        for stranger in (leader, self.omar_user):
            self.refused(lambda: R.for_person(self.eva.id, stranger, self.db), 403)
        self.refused(lambda: R.case_file(self.case.id, 1, self.lead, self.db), 403)       # the site never reads a file back
        self.refused(lambda: R.for_person(self.omar.id, self.lead, self.db), 404, "没有在收入职材料")
        offered = lambda user: next(r for r in H.prestart_overview(0, user, self.db)["items"] if r["employee_id"] == self.eva.id)["documents"]["can_hand_in"]
        ops = User(username="ops1", password_hash="x", display_name="Ops1", role="mgr", is_active=True, account_category="employee",
                   bound_warehouse="WH1")
        self.db.add(ops)
        self.db.commit()
        self.assertEqual((offered(self.lead), offered(self.hr), offered(ops)), (True, True, False))   # the button only where it works
        self.refused(lambda: R.for_person(self.eva.id, ops, self.db), 403)

    def test_the_site_is_told_when_a_list_goes_out_and_that_it_may_hand_in(self):
        note = self.mail("lead1")[0]
        self.assertEqual(note.subject, "新人的入职材料：Eva（YB-1）（6 项，2026-11-28 前）")
        self.assertIn("本人可以在手机上交；本人不方便的，你可以在「岗前准备」里点「代交」", note.body)
        self.assertIn("提交后的内容只有人事能看", note.body)
        self.assertIn("bring die Unterlagen zur Lagerleitung oder zur Personalabteilung", self.mail("eva")[0].body)
        nobody = Employee(emp_no="YB-5", name="Ali", source_type="own", status="active", primary_warehouse="WH1", join_date=START)
        self.db.add(nobody)
        self.db.flush()
        flow.open_case(self.db, nobody, "Hrone")
        self.db.commit()
        self.assertIn("本人没有登录账号，你可以在「岗前准备」里点「代交」", self.mail("lead1")[-1].body)
        self.assertEqual(self.mail(role="hr")[-1].subject, "入职材料要代交：Ali（YB-5）")

    def test_the_automation_centre_follows_the_stage_only(self):
        self.assertIn("onboarding_docs", automation.available(self.hr))
        self.assertNotIn("onboarding_docs", automation.available(self.lead))
        view = automation.source_view(self.db, self.hr, "onboarding_docs", self.case)
        self.assertEqual(view, {"source_id": self.case.id, "template": "onboarding_docs", "state": "collecting", "stage": "collecting",
                                "revision": str(self.case.version), "terminal": False, "href": f"/onboarding-docs?open={self.case.id}"})
        before = automation.fingerprint(view)
        self.hand_in("health", {"health_insurance": "AOK"})
        self.assertNotEqual(automation.fingerprint(automation.source_view(self.db, self.hr, "onboarding_docs", self.case)), before)
        automation.configure(self.db, self.hr, "onboarding_docs", True, 0)
        automation.scan(self.db, self.hr, "onboarding_docs")
        board = automation.flow(self.db, self.hr, "onboarding_docs")
        self.assertEqual([(s["key"], s["count"], s["terminal"]) for s in board["stages"]],
                         [("collecting", 0, False), ("checking", 1, False), ("complete", 0, True), ("cancelled", 0, True)])

    def test_hiring_from_the_talent_pool_opens_the_case(self):
        talent = TalentPool(name="Ben", phone="0151", position=None, pool_status="pool")
        self.db.add(talent)
        self.db.commit()
        with mock.patch.object(PR, "require_employee_assignment_scope"), mock.patch.object(PR, "minimum_wage_floor", return_value=12.82):
            out = PR.hire_from_talent(talent.id, PR.HireIn(join_date=START, account_password="Start-2026"), self.hr, self.db)
        case = self.db.scalar(select(OnboardingCase).where(OnboardingCase.employee_id == out["employee_id"]))
        self.assertEqual((case.status, case.due_date, case.created_by), ("collecting", DUE, "Hrone"))
        hired = self.db.get(Employee, out["employee_id"])
        account = self.db.get(User, hired.user_id)
        self.assertTrue(self.mail(account.username))                                      # the new hire got the list
        with mock.patch.object(flow, "open_case", side_effect=RuntimeError("boom")):       # a problem here never undoes a hire
            self.assertIsNone(flow.open_on_hire(self.db, self.omar, "Hrone"))
        self.db.commit()
        # a record entered for someone who started long ago is not a hire: nobody is written to unasked
        veteran = Employee(emp_no="YB-9", name="Vera", source_type="own", status="active", join_date=DAY - timedelta(days=15))
        recent = Employee(emp_no="YB-10", name="Rita", source_type="own", status="active", join_date=DAY - timedelta(days=14))
        self.db.add_all([veteran, recent])
        self.db.flush()
        self.assertIsNone(flow.open_on_hire(self.db, veteran, "Hrone"))
        self.assertIsNotNone(flow.open_on_hire(self.db, recent, "Hrone"))
        self.assertEqual(R.start_case(R.StartIn(employee_id=veteran.id), self.hr, self.db)["status"], "collecting")   # by hand: yes

    def test_the_pages_and_the_hooks_are_in_place(self):
        root = Path(__file__).resolve().parents[2]
        read = lambda path: (root / path).read_text(encoding="utf-8")
        nav = next(line for line in read("frontend/src/router/index.jsx").splitlines() if "key: 'onboarding_docs'" in line)
        self.assertIn("label: '入职材料'", nav)
        self.assertIn("roles: ['admin','hr']", nav)                                       # the papers are HR's
        app = read("frontend/src/App.jsx")
        self.assertIn("'/onboarding-docs': 'onboarding_docs'", app)
        self.assertIn('<Route path="/onboarding-docs" element={<ProtectedRoute><OnboardingDocs {...props} /></ProtectedRoute>} />', app)
        self.assertIn("{tabsOn && <ErrorBoundary><Suspense fallback={null}><OfficeOnboarding token={token} /></Suspense></ErrorBoundary>}", app)
        portal = read("frontend/src/pages/WorkerMobilePortal.jsx")
        self.assertIn("const handingIn = location.pathname === '/my-onboarding';", portal)
        self.assertIn("<OnboardingBanner data={onboarding} onOpen={() => navigate('/my-onboarding')} />", portal)
        self.assertIn("onboarding_docs: { title: '入职材料跟进', path: '/onboarding-docs'", read("frontend/src/pages/AutomationCenter.jsx"))
        prestart_page = read("frontend/src/pages/Prestart.jsx")
        self.assertIn("<Documents info={row.documents} onHandIn={() => setHandIn({ id: row.employee_id, name: row.name })} />", prestart_page)
        self.assertIn("{info.can_hand_in && <button", prestart_page)                    # 代交: the site hands in for the person
        self.assertIn("const base = `/api/v1/onboarding-docs/for/${employee.id}`;", read("frontend/src/components/HandInFor.jsx"))
        self.assertIn("{!forPerson && <button type=\"button\" className=\"mz-btn mz-btn-s\" onClick={() => view(file)}>",
                      read("frontend/src/components/MyOnboarding.jsx"))                    # no way to read a file back from there
        # every way an employee comes into being opens the case, and the hourly job follows it up
        for path in ("backend/routers/personnel.py", "backend/routers/employees.py"):
            self.assertIn("open_on_hire(db, emp, user.display_name)", read(path))
        self.assertIn('("onboarding document follow-up(s)"', read("backend/services/terminations.py"))
        # what the person reads is in German, English and Arabic
        staff = json.loads(read("frontend/src/i18n/ui-staff.json"))
        texts = [spec["label"] for spec in flow.ITEMS.values()] + ["入职材料", "入职材料还差 {n} 项", "请在 {date} 前提交", "人事的说明："]
        for text in texts:
            self.assertEqual(sorted(staff[text]), ["ar", "de", "en"], text)


if __name__ == "__main__":
    unittest.main()
