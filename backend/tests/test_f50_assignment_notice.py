"""F-50 (owner, 2026-12-27: 「让系统在每次派遣前自动给员工发客户名称和地址」): before every Überlassung the own worker is told in
the app who the hirer is and where (§ 11 Abs. 2 / 2a AÜG) — when the placement is saved, again when it changes, by the
hourly job when it could not be sent then; who has no account gets it on paper and HR records that."""
import re
from datetime import date, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.domain import WorkAssignment
from backend.models.hr_management import AssignmentNotice
from backend.models.message import MessageRead, SystemMessage
from backend.models.personnel import EmployeeContract
from backend.models.user import User
from backend.routers import staffing as ST
from backend.services import agents as A
from backend.services import assignment_notice as N
from backend.services import statutory as S
from backend.tests.test_p0_staffing_rules import TODAY, StaffingRulesFixture

START = date(2026, 11, 9)


class AssignmentNoticeTests(StaffingRulesFixture):
    def setUp(self):
        super().setUp()
        self.amazon.legal_form, self.amazon.address = "GmbH", "Kaltbandstraße 4\n44145 Dortmund"
        self.rita_login = User(username="rita", password_hash="x", display_name="Rita", role="worker", lang="pl", is_active=True)
        self.db.add(self.rita_login)
        self.db.flush()
        self.r_worker.user_id = self.rita_login.id
        self.db.commit()

    def notices(self):
        return self.db.scalars(select(AssignmentNotice).order_by(AssignmentNotice.id)).all()

    def inbox(self, username="rita"):
        return self.db.scalars(select(SystemMessage).where(SystemMessage.recipient == username).order_by(SystemMessage.id)).all()

    def ctx(self, today=TODAY):
        return A.Context(today=today, now=None, reader=None)

    # ── sent with the placement ─────────────────────────────────────────────
    def test_saving_the_placement_tells_the_worker_in_german_and_in_their_language(self):
        saved = self.place(self.r_worker, "P-AUEG-W1")
        self.assertEqual(saved["aueg_notice"], "sent")
        [msg] = self.inbox()
        for part in ("Leiharbeitnehmer", "Amazon DE (GmbH)", "Kaltbandstraße 4, 44145 Dortmund", "DTM2", "09.11.2026", "Rental 579 GmbH",
                     "§ 11 AÜG", "Pracodawca użytkownik", N.DIVIDER):
            self.assertIn(part, msg.body)
        self.assertLess(msg.body.index("Pracodawca użytkownik"), msg.body.index(N.DIVIDER))
        [row] = self.notices()
        self.assertEqual((row.kind, row.channel, row.hirer_name, row.given_on, row.text, row.message_id),
                         ("notice", "app", "Amazon DE (GmbH)", TODAY, msg.body, msg.id))
        self.assertEqual(N.send_due(self.db, TODAY), 0)                    # nothing twice
        self.assertEqual(len(self.inbox()), 1)

    def test_only_agency_work_of_own_people(self):
        self.assertIsNone(self.place(self.yb_worker, "P-WV-W3")["aueg_notice"])
        self.place(self.sup_worker, "P-WV-W3")
        self.assertEqual((N.placements(self.db, TODAY), self.notices()), ([], []))

    def test_a_change_of_what_was_told_is_told_again(self):
        saved = self.place(self.r_worker, "P-AUEG-W1")
        change = lambda **kw: ST.update_assignment(saved["id"], self.body(self.r_worker, kw.pop("package", "P-AUEG-W1"), **kw),
                                                   self.admin, self.db)
        change(planned_weekly_hours=35)                                    # not in the notice
        self.assertEqual(len(self.inbox()), 1)
        change(start=START + timedelta(days=1))
        self.assertIn("10.11.2026", self.inbox()[-1].body)
        self.assertIn("ersetzt die Mitteilung vom 02.11.2026", self.inbox()[-1].body)
        change(start=START + timedelta(days=1), package="P-AUEG-W2")       # another site of the same hirer
        self.assertIn("DUS4", self.inbox()[-1].body)
        self.assertEqual(len(self.inbox()), 3)
        self.amazon.address = "Neue Straße 1, 40210 Düsseldorf"            # the customer record: the hourly job sees it
        self.db.commit()
        self.assertEqual(N.send_due(self.db, TODAY), 1)
        self.assertIn("Neue Straße 1", self.inbox()[-1].body)
        self.amazon.address = None                                         # an emptied field is no new address
        self.db.commit()
        self.assertEqual(N.send_due(self.db, TODAY), 0)
        self.assertEqual(N.due(self.db, TODAY), [])

    def test_a_placement_that_does_not_start_is_called_off(self):
        saved = self.place(self.r_worker, "P-AUEG-W1")
        ST.update_assignment(saved["id"], self.body(self.r_worker, "P-AUEG-W1", status="cancelled"), self.admin, self.db)
        off = self.inbox()[-1]
        self.assertIn("entfällt", off.body)
        self.assertEqual([n.kind for n in self.notices()], ["notice", "cancelled"])
        self.assertEqual(N.send_due(self.db, TODAY), 0)
        # planned again: told again
        ST.update_assignment(saved["id"], self.body(self.r_worker, "P-AUEG-W1"), self.admin, self.db)
        self.assertEqual([n.kind for n in self.notices()], ["notice", "cancelled", "notice"])

    def test_the_end_of_a_running_placement_is_not_a_cancellation(self):
        saved = self.place(self.r_worker, "P-AUEG-W1", start=TODAY)
        self.db.get(WorkAssignment, saved["id"]).status = "completed"
        self.db.commit()
        self.assertEqual(N.send_due(self.db, TODAY + timedelta(days=5)), 0)
        self.assertEqual(len(self.inbox()), 1)

    def test_lending_within_the_group_names_the_borrowing_company(self):
        self.yb.address = "Yuanstr. 1, 40210 Düsseldorf"
        self.db.commit()
        out = self.lease(self.r_worker, self.r579, self.yb)
        self.assertEqual(out["aueg_notice"], "sent")
        self.assertIn("Entleiher (Firma): Yuan Bo GmbH\nAnschrift: Yuanstr. 1, 40210 Düsseldorf", self.inbox()[-1].body)

    def test_an_employer_nobody_recorded_is_not_guessed(self):
        """Test data showed the company of the system settings as the employer of somebody whose contract names none."""
        saved = self.place(self.r_worker, "P-AUEG-W1")
        self.assertIn("Ihr Arbeitgeber bleibt Rental 579 GmbH.", self.inbox()[-1].body)
        self.r_worker.entity_id = None
        for contract in self.db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == self.r_worker.id)):
            contract.employer_entity_id = None
        self.amazon.address = "Neue Straße 1, 40210 Düsseldorf"
        self.db.commit()
        with mock.patch("backend.services.settings_store.get_all", return_value={"company_name": "Irgendeine GmbH"}):
            N.send_due(self.db, TODAY)
            self.assertTrue(ST.print_assignment_notice("assignment", saved["id"], self.hr, self.db).body.startswith(b"%PDF"))
        self.assertIn("Neue Straße 1", self.inbox()[-1].body)
        self.assertNotIn("GmbH.", self.inbox()[-1].body)
        self.assertNotIn("Irgendeine", self.inbox()[-1].body)

    def test_the_saving_never_fails_because_of_the_notice(self):
        with mock.patch.object(N, "send_due", side_effect=RuntimeError("x")):
            saved = self.place(self.r_worker, "P-AUEG-W1")
        self.assertIsNone(saved["aueg_notice"])
        self.assertIsNotNone(self.db.get(WorkAssignment, saved["id"]))
        self.assertEqual(N.send_due(self.db, TODAY), 1)                    # the hourly job makes up for it

    # ── cannot be sent ──────────────────────────────────────────────────────
    def test_no_address_goes_to_finance_and_is_sent_once_it_is_there(self):
        self.amazon.address = "Dortmund"                                   # no street, no postcode
        self.db.commit()
        self.assertEqual(self.place(self.r_worker, "P-AUEG-W1")["aueg_notice"], "no_address")
        [f] = S.hirer_addresses(self.db, self.ctx())
        self.assertEqual((f.key, f.route, f.severity, f.href),
                         (f"hr.hirer_address:customer:{self.amazon.id}", "role:fin", "medium", "/finance?tab=customers"))
        self.assertEqual(S.hirer_addresses(self.db, self.ctx(START - timedelta(days=3)))[0].severity, "high")
        self.assertEqual(S.assignment_notices(self.db, self.ctx()), [])
        self.amazon.address = "Kaltbandstraße 4, 44145 Dortmund"
        self.db.commit()
        self.assertEqual(N.send_due(self.db, TODAY), 1)
        self.assertEqual(S.hirer_addresses(self.db, self.ctx()), [])

    def test_without_an_account_hr_hands_the_printed_notice_over(self):
        self.rita_login.is_active = False
        self.db.commit()
        saved = self.place(self.r_worker, "P-AUEG-W1")
        self.assertEqual(saved["aueg_notice"], "no_account")
        [f] = S.assignment_notices(self.db, self.ctx())
        self.assertEqual((f.key, f.route, f.employee), (f"hr.assignment_notice:assignment:{saved['id']}:{self.r_worker.id}", "role:hr", self.r_worker.id))

        pdf = ST.print_assignment_notice("assignment", saved["id"], self.hr, self.db)
        self.assertTrue(pdf.body.startswith(b"%PDF"))
        self.assertEqual(pdf.headers["cache-control"], "private, no-store")
        [row] = ST.list_assignment_notices(self.hr, self.db)
        self.assertEqual((row["state"], row["late"], row["address"]), ("no_account", False, "Kaltbandstraße 4, 44145 Dortmund"))
        self.refused(ST.handed_assignment_notice, "assignment", saved["id"], ST.NoticeHandedIn(given_on=TODAY + timedelta(days=1)), self.hr, self.db)
        self.assertEqual(self.notices(), [])
        ST.handed_assignment_notice("assignment", saved["id"], ST.NoticeHandedIn(given_on=TODAY), self.hr, self.db)
        [n] = self.notices()
        self.assertEqual((n.channel, n.given_on, n.created_by), ("paper", TODAY, "HR"))
        self.assertIn("Kaltbandstraße 4", n.text)
        self.assertEqual(ST.list_assignment_notices(self.hr, self.db)[0]["state"], "paper")
        self.assertEqual(S.assignment_notices(self.db, self.ctx()), [])

    def test_the_agent_item_records_the_paper_notice_with_its_text(self):
        self.rita_login.is_active = False
        self.db.commit()
        saved = self.place(self.r_worker, "P-AUEG-W1")
        item = mock.Mock(check="hr.assignment_notice", key=f"hr.assignment_notice:assignment:{saved['id']}:{self.r_worker.id}",
                         employee_id=self.r_worker.id)
        self.assertEqual([o["key"] for o in S.record_form(self.db, item, TODAY)["outcomes"]], ["handed"])
        said = S.record(self.db, item, done_on=TODAY, outcome="handed", note="", employee_ids=[], actor="HR", today=TODAY)
        self.assertIn("已书面交给本人并签收", said)
        self.assertEqual([(n.channel, n.source_id) for n in self.notices()], [("paper", saved["id"])])

    def test_a_late_notice_stays_visible_as_late_and_reading_is_shown(self):
        self.place(self.r_worker, "P-AUEG-W1", start=TODAY - timedelta(days=4))
        [row] = ST.list_assignment_notices(self.hr, self.db)
        self.assertEqual((row["state"], row["late"], row["read_at"]), ("sent", True, None))
        self.db.add(MessageRead(message_id=self.inbox()[0].id, username="rita"))
        self.db.commit()
        self.assertTrue(ST.list_assignment_notices(self.hr, self.db)[0]["read_at"])

    def test_only_hr_and_admin_see_the_notices(self):
        saved = self.place(self.r_worker, "P-AUEG-W1")
        for user in (self.mgr, self.rita_login):
            for call in (lambda: ST.list_assignment_notices(user, self.db),
                         lambda: ST.print_assignment_notice("assignment", saved["id"], user, self.db),
                         lambda: ST.handed_assignment_notice("assignment", saved["id"], ST.NoticeHandedIn(given_on=TODAY), user, self.db)):
                with self.assertRaises(HTTPException) as cm:
                    call()
                self.assertEqual(cm.exception.status_code, 403)

    def test_every_language_has_every_text(self):
        for lang, texts in N.TEXT.items():
            self.assertEqual(set(texts), set(N.TEXT["de"]), lang)
            for key, text in texts.items():
                self.assertEqual(set(re.findall(r"{\w+}", text)), set(re.findall(r"{\w+}", N.TEXT["de"][key])), (lang, key))
        self.assertEqual((N._language(None), N._language("de-DE"), N._language("ro")), ("zh", "de", "en"))
