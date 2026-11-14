"""F-31 step 2 (docs/组织架构与权限分级决策.md 5): 部门兼任 appointments and 身份切换 — the session carries the appointment,
every request re-checks it and runs in that function's role and permission template only; 人事 + 财务 is an
incompatible pair only admin / chair / CEO may appoint; every audit row says in which function it was done."""
import json
import unittest
from datetime import date, timedelta
from unittest import mock

import jwt
from fastapi import HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

import backend.config as cfg
from backend.database import Base
from backend.middleware.auth import get_current_user, token_for
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.org_structure import Department, DepartmentAssignment
from backend.models.user import User
from backend.routers import auth as auth_router
from backend.routers import org as org_router
from backend.services import acting, departments as dept
from backend.services.access import permissions, ROLE_PERMISSIONS

TODAY = date(2026, 11, 14)


def request(token):
    return Request({"type": "http", "http_version": "1.1", "method": "GET", "scheme": "https", "path": "/api/v1/x",
                    "raw_path": b"/api/v1/x", "query_string": b"", "headers": [(b"authorization", f"Bearer {token}".encode())],
                    "client": ("127.0.0.1", 1), "server": ("testserver", 443)})


class ActingTests(unittest.TestCase):
    def setUp(self):
        self.today = mock.patch("backend.services.acting.business_date", return_value=TODAY)
        self.today.start()
        self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)               # cleanups run last-in first-out: after every session
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                           is_active=True, account_category="employee", **kw)
        self.chair, self.ceo, self.admin = mk("chair", "chair"), mk("ceo", "ceo"), mk("root", "admin")
        self.hrmgr, self.findir = mk("hrmgr", "hr"), mk("findir", "fin")
        self.clerk = mk("clerk", "office_admin", permissions=json.dumps(["employees.read"]), bound_warehouse="W1",
                        can_delegate_permissions=True)
        self.lead = mk("lead", "warehouse_manager", bound_warehouse="W1")
        self.client = mk("kunde", "client")
        self.db.add_all([self.chair, self.ceo, self.admin, self.hrmgr, self.findir, self.clerk, self.lead, self.client])
        self.db.flush()
        dept.ensure_seed(self.db)
        self.by("人事商务").head_user_id = self.hrmgr.id
        self.by("财务行政").head_user_id = self.findir.id
        self.db.add(Employee(emp_no="YB-1", name="Clerk", source_type="own", status="active", user_id=self.clerk.id,
                             department="行政"))
        self.db.commit()

    def tearDown(self):
        self.today.stop()
        self.db.close()

    def by(self, name):
        return self.db.scalar(select(Department).where(Department.name == name))

    def appoint(self, by, **body):
        body = {"username": "clerk", "department_id": self.by("商务").id, "role": "hr", "start_date": TODAY.isoformat(),
                "end_date": (TODAY + timedelta(days=90)).isoformat(), "reason": "Vertretung Personal", **body}
        return org_router.create_assignment(body, by, self.db)

    # ── appointing ──

    def test_who_may_appoint(self):
        made = self.appoint(self.hrmgr)                                   # head of 人事商务 → 商务
        self.assertEqual((made["role"], made["department"], made["incompatible"]), ("hr", "商务", False))
        with self.assertRaises(HTTPException) as caught:
            self.appoint(self.hrmgr, department_id=self.by("行政").id)     # not his department
        self.assertEqual(caught.exception.status_code, 403)
        self.appoint(self.findir, username="lead", department_id=self.by("行政").id, role="fin")
        self.appoint(self.ceo, department_id=self.by("运营").id, role="mgr")
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "department_assignment.create"))
        self.assertEqual(json.loads(log.detail)["username"], "clerk")

    def test_the_rules_of_an_appointment(self):
        bad = [({"role": "admin"}, "只能是"), ({"role": "ceo"}, "只能是"), ({"role": "office_admin"}, "主角色相同"),
               ({"start_date": (TODAY - timedelta(days=1)).isoformat()}, "早于今天"),
               ({"end_date": (TODAY + timedelta(days=365)).isoformat()}, "最长 365 天"),
               ({"end_date": (TODAY - timedelta(days=1)).isoformat()}, "不能早于"),
               ({"reason": " "}, "理由"), ({"username": "kunde"}, "内部账号"), ({"department_id": 999}, "部门")]
        for body, text in bad:
            with self.assertRaises(HTTPException, msg=body) as caught:
                self.appoint(self.ceo, **body)
            self.assertIn(text, caught.exception.detail)
        self.appoint(self.ceo, end_date=(TODAY + timedelta(days=364)).isoformat())     # 365 days with the first one
        with self.assertRaises(HTTPException) as caught:
            self.appoint(self.ceo)
        self.assertIn("已经有同一部门", caught.exception.detail)

    def test_hr_and_fin_on_one_person_only_by_admin_chair_ceo_with_a_reason(self):
        self.appoint(self.hrmgr)                                          # clerk: hr in 商务
        with self.assertRaises(HTTPException) as caught:                  # + fin in 行政 by the head of 财务行政
            self.appoint(self.findir, department_id=self.by("行政").id, role="fin")
        self.assertEqual(caught.exception.status_code, 403)
        with self.assertRaises(HTTPException) as caught:
            self.appoint(self.chair, department_id=self.by("行政").id, role="fin", reason="kurz")
        self.assertIn("至少 10 个字", caught.exception.detail)
        made = self.appoint(self.chair, department_id=self.by("行政").id, role="fin", reason="Urlaubsvertretung bis Jahresende")
        self.assertTrue(made["incompatible"])
        with self.assertRaises(HTTPException):                            # a fin account acting as hr: incompatible
            self.appoint(self.hrmgr, username="findir")

    # ── switching ──

    def login_as(self, account, acting_id=None):
        token = token_for(account, acting_id=acting_id)
        db = self.Session()
        self.addCleanup(db.close)
        req = request(token)
        return get_current_user(req, HTTPAuthorizationCredentials(scheme="Bearer", credentials=token), db), db, req

    def test_a_switched_request_runs_in_the_function_only_and_survives_a_commit(self):
        made = self.appoint(self.hrmgr)
        user, db, req = self.login_as(self.clerk, made["id"])
        self.assertEqual((user.role, req.state.acting_id), ("hr", made["id"]))
        self.assertEqual(acting.primary_role(user), "office_admin")
        self.assertEqual(permissions(user), set(ROLE_PERMISSIONS["hr"]))          # not its custom list
        self.assertEqual((user.bound_warehouse, user.can_delegate_permissions), (None, False))
        self.assertEqual(db.info["actor"], ("clerk", f"hr@acting#{made['id']}"))
        db.add(AuditLog(username=user.username, action="x"))
        db.commit()                                                                # expires the account …
        self.assertEqual(user.role, "hr")                                          # … and the switch holds
        self.assertEqual(db.scalar(select(AuditLog).where(AuditLog.action == "x")).acting_as, f"hr@商务#{made['id']}")
        self.db.expire_all()
        stored = self.db.get(User, self.clerk.id)                                  # nothing written to the account
        self.assertEqual((stored.role, stored.bound_warehouse, stored.can_delegate_permissions), ("office_admin", "W1", True))

    def test_an_ended_or_expired_or_foreign_appointment_falls_back_to_the_own_role(self):
        made = self.appoint(self.hrmgr)
        org_router.end_assignment(made["id"], {"reason": "zurück"}, self.hrmgr, self.db)
        user, _, req = self.login_as(self.clerk, made["id"])
        self.assertEqual((user.role, req.state.acting_id), ("office_admin", None))
        later = self.appoint(self.hrmgr, start_date=(TODAY + timedelta(days=1)).isoformat())
        self.assertEqual(self.login_as(self.clerk, later["id"])[0].role, "office_admin")   # not started yet
        self.assertEqual(self.login_as(self.lead, later["id"])[0].role, "warehouse_manager")  # not his

    def test_a_mgr_function_keeps_the_site_bindings(self):
        made = self.appoint(self.ceo, username="lead", department_id=self.by("运营").id, role="mgr")
        user, _, _ = self.login_as(self.lead, made["id"])
        self.assertEqual((user.role, user.bound_warehouse), ("mgr", "W1"))

    def test_the_switch_endpoint_and_me(self):
        made = self.appoint(self.hrmgr)
        user, db, req = self.login_as(self.clerk)
        me = auth_router._user_out(user, db)
        self.assertEqual((me.primary_role, me.acting), ("office_admin", None))
        self.assertEqual([(o["role"], o["department"]) for o in me.acting_options], [("hr", "商务")])
        out = auth_router.switch_acting(req, Response(), {"assignment_id": made["id"]}, user, db)
        claims = jwt.decode(out["access_token"], cfg.JWT_SECRET, algorithms=[cfg.JWT_ALGORITHM])
        self.assertEqual((claims["act"], claims["role"]), (made["id"], "office_admin"))
        switched, db2, req2 = self.login_as(self.clerk, made["id"])
        me = auth_router._user_out(switched, db2)
        self.assertEqual((me.role, me.primary_role, me.acting["department"]), ("hr", "office_admin", "商务"))
        refreshed = auth_router.refresh_token(req2, Response(), switched)            # a refresh keeps the switch
        self.assertEqual(jwt.decode(refreshed["access_token"], cfg.JWT_SECRET, algorithms=[cfg.JWT_ALGORITHM])["act"], made["id"])
        back = auth_router.switch_acting(req2, Response(), {"assignment_id": None}, switched, db2)
        self.assertNotIn("act", jwt.decode(back["access_token"], cfg.JWT_SECRET, algorithms=[cfg.JWT_ALGORITHM]))
        other = self.appoint(self.ceo, username="lead", department_id=self.by("运营").id, role="mgr")
        with self.assertRaises(HTTPException):
            auth_router.switch_acting(req, Response(), {"assignment_id": other["id"]}, user, db)
        switches = self.db.scalars(select(AuditLog).where(AuditLog.action == "acting.switch")).all()
        self.assertEqual(len(switches), 2)

    # ── ending, listing, the chart ──

    def test_who_may_end_and_who_sees_the_list(self):
        made = self.appoint(self.hrmgr)
        with self.assertRaises(HTTPException) as caught:
            org_router.end_assignment(made["id"], {}, self.findir, self.db)
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(len(org_router.list_assignments(0, self.clerk, self.db)), 1)     # their own
        self.assertEqual(len(org_router.list_assignments(0, self.findir, self.db)), 0)    # not his department
        self.assertEqual(len(org_router.list_assignments(0, self.hrmgr, self.db)), 1)
        chart = org_router.list_departments(self.lead, self.db)
        self.assertEqual([(a["display_name"], a["role"]) for a in chart["assignments"]], [("Clerk", "hr")])
        self.assertNotIn("reason", chart["assignments"][0])
        self.assertEqual(chart["can_appoint"], [])
        org_router.end_assignment(made["id"], {}, self.clerk, self.db)                   # the appointee may end it
        self.assertEqual(org_router.list_departments(self.lead, self.db)["assignments"], [])
        self.assertEqual(len(org_router.list_assignments(1, self.ceo, self.db)), 1)
        with self.assertRaises(HTTPException) as caught:
            org_router.delete_department(self.by("商务").id, self.ceo, self.db)
        self.assertIn("兼任记录", caught.exception.detail)


if __name__ == "__main__":
    unittest.main()
