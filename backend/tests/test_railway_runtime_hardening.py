"""Tests for Railway runtime hardening: zero-downtime /health, gzip, security headers, locks, and dashboard aggregates."""
from __future__ import annotations

from datetime import datetime
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import backend.main as main_mod
from backend.database import Base
from backend.models.commission import CommissionRecord
from backend.models.referral import ReferralRecord
from backend.models.user import User
from backend.routers.dashboard import commission_summary, referral_summary
from backend.services.pg_lock import try_advisory_lock


class RailwayRuntimeHardeningTests(unittest.TestCase):
    def setUp(self):
        self._orig_ready = main_mod._db_ready
        self._orig_failed = main_mod._db_failed
        self._orig_status = main_mod._db_status

    def tearDown(self):
        with main_mod._db_lock:
            main_mod._db_ready = self._orig_ready
            main_mod._db_failed = self._orig_failed
            main_mod._db_status = self._orig_status

    def test_health_returns_503_before_ready_and_200_after_ready(self):
        client = TestClient(main_mod.app)
        with main_mod._db_lock:
            main_mod._db_ready = False
            main_mod._db_failed = False
            main_mod._db_status = "initializing_schema"
        r = client.get("/health")
        self.assertEqual(r.status_code, 503)
        self.assertFalse(r.json()["db_ready"])
        self.assertEqual(r.json()["status"], "starting")

        with main_mod._db_lock:
            main_mod._db_ready = True
            main_mod._db_status = "ok"
        r2 = client.get("/health")
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["db_ready"])
        self.assertEqual(r2.json()["status"], "ok")

    def test_security_headers_and_hsts_over_https_proxy(self):
        client = TestClient(main_mod.app)
        with main_mod._db_lock:
            main_mod._db_ready = True
        r = client.get("/health", headers={"X-Forwarded-Proto": "https"})
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r.headers.get("x-frame-options"), "SAMEORIGIN")
        self.assertEqual(r.headers.get("referrer-policy"), "strict-origin-when-cross-origin")
        self.assertIn("geolocation=(self)", r.headers.get("permissions-policy", ""))
        self.assertIn("max-age=31536000", r.headers.get("strict-transport-security", ""))

    def test_advisory_lock_prevents_concurrent_reentry(self):
        with try_advisory_lock(99887766) as first:
            self.assertTrue(first)
            with try_advisory_lock(99887766) as second:
                self.assertFalse(second)
        with try_advisory_lock(99887766) as after:
            self.assertTrue(after)

    def test_dashboard_single_pass_summaries(self):
        from backend.models.employee import Employee
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            admin = User(username="admin_test", password_hash="x", display_name="Admin", role="admin", is_active=True)
            emp = Employee(emp_no="YB-T01", name="RefA", grade="P2", biz_line="579", source_type="own", status="active")
            db.add_all([admin, emp])
            db.flush()
            now = datetime.utcnow()
            db.add_all([
                ReferralRecord(
                    referral_no="REF-001", referrer_emp_id=emp.id, referrer_emp_no=emp.emp_no,
                    referrer_name="RefA", referrer_grade="P2", referee_name="Cand1",
                    referee_target_grade="P1", reward_tier="P1_P4", status="onboarded",
                    reward_total_paid=60.0, reward_total_pending=40.0, submitted_at=now,
                ),
                ReferralRecord(
                    referral_no="REF-002", referrer_emp_id=emp.id, referrer_emp_no=emp.emp_no,
                    referrer_name="RefA", referrer_grade="P2", referee_name="Cand2",
                    referee_target_grade="P1", reward_tier="P1_P4", status="completed",
                    reward_total_paid=300.0, reward_total_pending=0.0, submitted_at=now,
                ),
                ReferralRecord(
                    referral_no="REF-003", referrer_emp_id=emp.id, referrer_emp_no=emp.emp_no,
                    referrer_name="RefB", referrer_grade="P2", referee_name="Cand3",
                    referee_target_grade="P1", reward_tier="P1_P4", status="cancelled",
                    reward_total_paid=0.0, reward_total_pending=0.0, submitted_at=now,
                ),
                CommissionRecord(
                    commission_no="COM-001", referrer_name="P1", referrer_type="individual",
                    client_name="C1", tier="gold", commission_rate=5.0, status="active",
                    total_paid=500.0, total_pending=100.0,
                ),
                CommissionRecord(
                    commission_no="COM-002", referrer_name="P2", referrer_type="individual",
                    client_name="C2", tier="gold", commission_rate=5.0, status="active",
                    total_paid=200.0, total_pending=50.0,
                ),
                CommissionRecord(
                    commission_no="COM-003", referrer_name="P3", referrer_type="individual",
                    client_name="C3", tier="silver", commission_rate=4.0, status="expired",
                    total_paid=100.0, total_pending=0.0,
                ),
            ])
            db.commit()

            ref = referral_summary(user=admin, db=db)
            self.assertEqual(ref["total"], 3)
            self.assertEqual(ref["active"], 1)
            self.assertEqual(ref["completed"], 1)
            self.assertEqual(ref["this_month"], 2)
            self.assertEqual(ref["total_paid"], 360.0)
            self.assertEqual(ref["total_pending"], 40.0)

            comm = commission_summary(user=admin, db=db)
            self.assertEqual(comm["total"], 3)
            self.assertEqual(comm["active"], 2)
            self.assertEqual(comm["total_paid"], 800.0)
            self.assertEqual(comm["total_pending"], 150.0)
            self.assertEqual(comm["tier_breakdown"], {"bronze": 0, "silver": 0, "gold": 2, "platinum": 0})
        finally:
            db.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
