"""F-29: the personnel data of the personnel file (tax class, permit, ID validity, bank, employment kind, ...): kept for
reference, checked, shown masked in lists, visible by role, every change in the audit log, the structured permit in the
roster status and the assignment readiness, the missing items and the expiring dates."""
import json
import unittest
from datetime import date, timedelta

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.user import User
from backend.routers import employees as E
from backend.schemas.employee import EmployeeOut, EmployeeUpdate
from backend.services import personnel_data as P
from backend.services.access import business_date

TODAY = business_date()


class PersonnelDataTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr", is_active=True)
        self.worker = User(username="anna", password_hash="x", display_name="Anna", role="worker", is_active=True)
        self.db.add_all([self.hr, self.worker])
        self.db.flush()
        self.emp = Employee(emp_no="YB-2026-001", name="Anna", source_type="own", status="active", user_id=self.worker.id)
        self.db.add(self.emp)
        self.db.commit()

    def put(self, user=None, **fields):
        return E.update_employee(self.emp.id, EmployeeUpdate(**fields), user or self.hr, self.db)

    def test_the_new_fields_are_saved_normalised_and_the_old_dropped_ones_too(self):
        self.put(tax_class="4", tax_factor="0,912", child_allowances="1,5", bic="cobade ffxxx", church_tax=False,
                 employment_kind="main", sv_person_group="101", permit_type="residence_permit",
                 permit_valid_until=TODAY + timedelta(days=400), permit_work_allowed="restricted",
                 permit_restriction="nur bei Rental 579", id_valid_until=TODAY + timedelta(days=900),
                 id_type="Reisepass", id_number="C01X00T47", health_insurance="AOK", whatsapp="+4915100000", wechat="anna1")
        self.db.refresh(self.emp)
        self.assertEqual((self.emp.tax_class, self.emp.tax_factor, self.emp.child_allowances, self.emp.bic), ("4", "0.912", "1.5", "COBADEFFXXX"))
        self.assertEqual((self.emp.church_tax, self.emp.employment_kind, self.emp.sv_person_group), (False, "main", "101"))
        self.assertEqual((self.emp.permit_type, self.emp.permit_work_allowed), ("residence_permit", "restricted"))
        # these five were shown in the personnel file but dropped on save before F-29
        self.assertEqual((self.emp.id_type, self.emp.id_number, self.emp.health_insurance, self.emp.whatsapp, self.emp.wechat),
                         ("Reisepass", "C01X00T47", "AOK", "+4915100000", "anna1"))
        self.put(permit_type="", bic="")                                             # an emptied field is cleared
        self.db.refresh(self.emp)
        self.assertEqual((self.emp.permit_type, self.emp.bic), (None, None))

    def test_wrong_values_are_refused(self):
        for bad in ({"tax_class": "7"}, {"tax_factor": "1.2"}, {"tax_factor": "0.000"}, {"child_allowances": "0.7"},
                    {"child_allowances": "zwei"}, {"bic": "COBA"}, {"sv_person_group": "10"}, {"employment_kind": "both"},
                    {"permit_type": "passport"}, {"permit_work_allowed": "maybe"}):
            with self.assertRaises(ValidationError, msg=bad):
                EmployeeUpdate(**bad)

    def test_the_factor_goes_with_class_4_only(self):
        with self.assertRaises(HTTPException) as caught:
            self.put(tax_class="1", tax_factor="0.900")
        self.assertEqual(caught.exception.status_code, 400)
        self.put(tax_class="4", tax_factor="0.900")
        with self.assertRaises(HTTPException):
            self.put(tax_class="3")                                                  # the stored factor no longer fits
        self.put(tax_class="3", tax_factor=None)

    def test_lists_mask_identifiers_and_a_masked_value_sent_back_is_not_saved(self):
        self.put(iban="DE89370400440532013000", tax_id="12345678901", social_security_no="12150385M123",
                 id_number="C01X00T47", permit_number="Y12345678", permit_type="blue_card")
        row = next(r for r in E.list_employees(status=None, biz_line=None, source_type=None, q=None, skip=0, limit=100, user=self.hr, db=self.db) if r["id"] == self.emp.id)
        self.assertEqual(row["iban"], "•••• 3000")
        self.assertEqual((row["tax_id"], row["social_security_no"], row["id_number"], row["permit_number"]),
                         ("•••• 8901", "•••• M123", "•••• 0T47", "•••• 5678"))
        self.assertEqual(E.get_employee(self.emp.id, user=self.hr, db=self.db)["iban"], "DE89370400440532013000")   # one record: in full
        with self.assertRaises(HTTPException) as caught:
            self.put(iban=row["iban"])
        self.assertEqual(caught.exception.status_code, 400)
        self.db.refresh(self.emp)
        self.assertEqual(self.emp.iban, "DE89370400440532013000")

    def test_finance_sees_the_tax_and_bank_part_and_nobody_else_the_permit_or_art9_data(self):
        self.put(tax_class="1", bic="COBADEFFXXX", permit_type="visa", severe_disability=True, church_tax=True)
        full = EmployeeOut.model_validate(self.emp).model_dump()
        fin = E._strip_sensitive(dict(full), "fin")
        self.assertEqual((fin["tax_class"], fin["bic"], fin["church_tax"]), ("1", "COBADEFFXXX", True))
        self.assertIsNone(fin["permit_type"])
        self.assertIsNone(fin["severe_disability"])
        wh = E._strip_sensitive(dict(full), "wh")
        self.assertTrue(all(wh[k] is None for k in ("tax_class", "bic", "church_tax", "permit_type", "severe_disability", "iban")))

    def test_an_account_outside_hr_does_not_overwrite_art9_data(self):
        self.put(severe_disability=True, church_tax=True)
        from backend.models.warehouse import Warehouse
        self.db.add(Warehouse(code="W1", name="W1", status="active"))
        self.emp.primary_warehouse = "W1"
        mgr = User(username="m1", password_hash="x", display_name="M", role="wh", is_active=True, bound_warehouse="W1",
                   permissions=json.dumps(["employees.read", "employees.write"]))
        self.db.add(mgr)
        self.db.commit()
        self.put(user=mgr, severe_disability=None, church_tax=None, phone="0151")
        self.db.refresh(self.emp)
        self.assertEqual((self.emp.severe_disability, self.emp.church_tax, self.emp.phone), (True, True, "0151"))

    def test_every_change_is_in_the_audit_log_with_identifiers_masked(self):
        self.put(iban="DE89370400440532013000", tax_class="1", phone="0151")
        self.put(iban="DE02120300000000202051")
        entries = self.db.scalars(select(AuditLog).where(AuditLog.target_table == "employees").order_by(AuditLog.id)).all()
        self.assertEqual([e.action for e in entries], ["employee.update", "employee.update"])
        self.assertIn("iban: — → •••• 3000", entries[0].detail)
        self.assertIn("tax_class: — → （已填）", entries[0].detail)
        self.assertIn("phone: — → 0151", entries[0].detail)
        self.assertIn("iban: •••• 3000 → •••• 2051", entries[1].detail)
        self.assertNotIn("0532013000", entries[0].detail + entries[1].detail)
        self.put(phone="0151")                                                        # nothing changed: nothing logged
        self.assertEqual(len(self.db.scalars(select(AuditLog).where(AuditLog.target_table == "employees")).all()), 2)

    def test_the_permit_status_of_the_file(self):
        e = Employee(emp_no="X", name="X")
        self.assertIsNone(P.permit_status(e, TODAY))                                  # not filled: the documents decide
        e.permit_type = "not_required"
        self.assertEqual(P.permit_status(e, TODAY), "not_required")
        e.permit_type, e.permit_work_allowed = "residence_permit", "no"
        self.assertEqual(P.permit_status(e, TODAY), "not_allowed")
        e.permit_work_allowed = "restricted"
        self.assertEqual(P.permit_status(e, TODAY), "review")                         # no end date on a limited permit
        e.permit_valid_until = TODAY
        self.assertEqual(P.permit_status(e, TODAY), "valid")
        self.assertEqual(P.permit_status(e, TODAY + timedelta(days=1)), "expired")
        e.permit_type, e.permit_valid_until = "settlement_permit", None
        self.assertEqual(P.permit_status(e, TODAY), "valid")                          # a settlement permit has none
        self.assertTrue(P.permit_covers(e, TODAY))
        e.permit_work_allowed = "no"
        self.assertFalse(P.permit_covers(e, TODAY))

    def test_the_roster_status_uses_the_file_and_falls_back_to_the_documents(self):
        from backend.routers.hr_management import _work_authorization_statuses
        other = Employee(emp_no="YB-2026-002", name="Ben", source_type="own", status="active")
        self.db.add(other)
        self.db.commit()
        self.put(permit_type="not_required")
        statuses = _work_authorization_statuses(self.db, [self.emp.id, other.id], TODAY)
        self.assertEqual(statuses, {self.emp.id: "not_required", other.id: "not_recorded"})

    def test_the_missing_items_and_the_expiring_dates(self):
        self.assertEqual(P.profile_missing(self.emp), [label for _, label in P.PROFILE_ITEMS])
        self.put(birth_date=date(1990, 1, 1), address="Hauptstr. 1", id_number="C01", id_valid_until=TODAY + timedelta(days=30),
                 tax_id="12345678901", tax_class="1", social_security_no="12150385M123", health_insurance="AOK",
                 iban="DE89370400440532013000", permit_type="residence_permit")
        self.db.refresh(self.emp)
        self.assertEqual(P.profile_missing(self.emp), ["许可有效期"])                  # a limited permit needs its end date
        self.put(permit_valid_until=TODAY + timedelta(days=500))
        self.db.refresh(self.emp)
        self.assertEqual(P.profile_missing(self.emp), [])
        self.assertEqual(P.expiring_items(self.emp, TODAY), ["证件"])                  # the ID ends within 60 days
        supplier_staff = Employee(emp_no="S", name="S", source_type="supplier")
        self.assertIsNone(P.profile_missing(supplier_staff))


class ReadinessPermitTests(unittest.TestCase):
    """The assignment readiness takes the permit of the personnel file: a valid one needs no document, a refused or
    expired one blocks even when the onboarding task says done."""

    def test_the_permit_of_the_file_decides_the_work_authorization_item(self):
        from backend.services.hr_readiness import employee_assignment_readiness
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        from backend.models.hr_management import EmployeeOnboardingTask
        emp = Employee(emp_no="R1", name="R", source_type="own", status="active")
        db.add(emp)
        db.flush()
        db.add(EmployeeOnboardingTask(employee_id=emp.id, task_code="work_authorization", title="工作资格核验", category="compliance",
                                      required=True, status="completed"))
        db.commit()

        def permit_blockers():
            return [b for b in employee_assignment_readiness(db, emp.id, TODAY)["blockers"] if "许可" in b or "工作资格" in b]
        self.assertTrue(permit_blockers())                                             # no document, nothing in the file
        emp.permit_type, emp.permit_valid_until, emp.permit_work_allowed = "residence_permit", TODAY + timedelta(days=10), "yes"
        db.commit()
        self.assertEqual(permit_blockers(), [])                                        # the file's permit is enough
        emp.permit_work_allowed = "no"
        db.commit()
        self.assertEqual(permit_blockers(), ["人事档案里的工作许可在派工日期无效或不允许工作"])
        emp.permit_work_allowed, emp.permit_valid_until = "yes", TODAY - timedelta(days=1)
        db.commit()
        self.assertEqual(permit_blockers(), ["人事档案里的工作许可在派工日期无效或不允许工作"])


if __name__ == "__main__":
    unittest.main()
