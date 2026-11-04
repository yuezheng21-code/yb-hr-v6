"""登录名 (services/login_id, 2026-11-04): usernames are letters and digits only; login takes the username in any case,
the 工号 (with or without dashes, full-width too) or an e-mail (the account's, else the employee record's), always with the
password; an ambiguous e-mail or 工号 signs nobody in; an account HR does not name is named after the person."""
import unittest
from types import SimpleNamespace

import bcrypt
from fastapi import HTTPException, Response
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from backend.database import Base
from backend.models.employee import Employee
from backend.models.user import User
from backend.routers.auth import login
from backend.schemas.user import LoginIn
from backend.services import login_guard
from backend.services.login_id import (check_account_email, check_employee_email, clean_username, default_username,
                                       find_account, from_name)

PASSWORD = "safe-password"


def request(ip="127.0.0.1"):
    return Request({"type": "http", "http_version": "1.1", "method": "POST", "scheme": "https", "path": "/api/v1/auth/login",
                    "raw_path": b"/api/v1/auth/login", "query_string": b"", "headers": [], "client": (ip, 1),
                    "server": ("testserver", 443)})


class _AccountsCase(unittest.TestCase):
    """Anna (account anna01, record YB-2026-012 with anna@example.de), Ben (ben02 with ben@example.de, YB-2026-013) and an
    account named before the rule (sg_worker9)."""

    def setUp(self):
        login_guard._failures.clear()
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        pw = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
        self.anna = User(username="anna01", password_hash=pw, display_name="Anna", role="worker", is_active=True)
        self.ben = User(username="ben02", password_hash=pw, display_name="Ben", role="worker", is_active=True,
                        email="ben@example.de")
        self.legacy = User(username="sg_worker9", password_hash=pw, display_name="Legacy", role="worker", is_active=True)
        self.db.add_all([self.anna, self.ben, self.legacy])
        self.db.flush()
        self.db.add_all([
            Employee(emp_no="YB-2026-012", name="Anna", status="active", user_id=self.anna.id, email="anna@example.de"),
            Employee(emp_no="YB-2026-013", name="Ben", status="active", user_id=self.ben.id),
        ])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()
        login_guard._failures.clear()

    def sign_in(self, name, password=PASSWORD, ip="127.0.0.1"):
        return login(LoginIn(username=name, password=password), request(ip), Response(), self.db).user.username


class LoginIdTests(_AccountsCase):

    def test_username_any_case_and_spaces(self):
        self.assertEqual(self.sign_in("Anna01"), "anna01")       # a phone capitalises the first letter
        self.assertEqual(self.sign_in("  ANNA01 "), "anna01")
        self.assertEqual(self.sign_in("sg_worker9"), "sg_worker9")  # names made before the rule keep working

    def test_emp_no_with_or_without_dashes(self):
        for typed in ("YB-2026-012", "yb-2026-012", "yb2026012", " YB 2026 012 ", "ＹＢ－２０２６－０１２", "YB–2026–012"):
            self.assertEqual(self.sign_in(typed), "anna01", typed)
        with self.assertRaises(HTTPException) as e:   # a login name, never a credential: the password is still checked
            self.sign_in("YB-2026-012", "wrong-password")
        self.assertEqual(e.exception.status_code, 401)

    def test_emp_no_of_an_inactive_account_or_an_unlinked_record_signs_nobody_in(self):
        self.db.add(Employee(emp_no="YB-2026-020", name="No Account", status="active"))
        self.anna.is_active = False
        self.db.commit()
        self.assertIsNone(find_account(self.db, "YB-2026-020"))
        self.assertIsNone(find_account(self.db, "YB-2026-012"))

    def test_a_username_wins_over_an_emp_no_that_reads_the_same(self):
        pw = self.anna.password_hash
        self.db.add(User(username="yb2026013", password_hash=pw, display_name="Other", role="worker", is_active=True))
        self.db.commit()
        self.assertEqual(find_account(self.db, "yb2026013").username, "yb2026013")   # Ben's 工号 without dashes
        self.assertEqual(find_account(self.db, "YB-2026-013").username, "ben02")     # typed with dashes: Ben

    def test_email_of_account_or_employee_record(self):
        self.assertEqual(self.sign_in("Ben@Example.de"), "ben02")     # 用户管理 e-mail
        self.assertEqual(self.sign_in("anna@example.de"), "anna01")   # 员工档案 e-mail

    def test_wrong_password_and_unknown_are_the_same_answer(self):
        for name, pw in (("anna@example.de", "wrong-password"), ("nobody@example.de", PASSWORD), ("YB-2026-099", PASSWORD)):
            with self.assertRaises(HTTPException) as e:
                self.sign_in(name, pw)
            self.assertEqual((e.exception.status_code, e.exception.detail), (401, "用户名或密码错误"))

    def test_lockout_counts_per_account_whichever_name_is_typed(self):
        # 35 failures from 35 addresses (under the per-address limit) by username, e-mail and 工号: the account limit
        for i in range(35):
            with self.assertRaises(HTTPException):
                self.sign_in(("Anna01", "anna@example.de", "YB-2026-012")[i % 3], "wrong-password", ip=f"10.0.0.{i + 1}")
        with self.assertRaises(HTTPException) as e:
            self.sign_in("ANNA@example.de", ip="10.0.1.1")   # right password, new address: the same account, still locked
        self.assertEqual(e.exception.status_code, 429)
        self.assertIn("该账号", e.exception.detail)

    def test_ambiguous_email_or_inactive_account_signs_nobody_in(self):
        self.db.add(Employee(emp_no="YB-2026-014", name="Cem", status="active", user_id=self.legacy.id, email="anna@example.de"))
        self.db.commit()
        self.assertIsNone(find_account(self.db, "anna@example.de"))   # on two people's records: use the username
        self.ben.is_active = False
        self.db.commit()
        self.assertIsNone(find_account(self.db, "ben@example.de"))

    def test_a_username_made_before_the_rule_with_an_at_sign_keeps_working(self):
        pw = self.anna.password_hash
        self.db.add(User(username="lager@yb", password_hash=pw, display_name="Old", role="worker", is_active=True))
        self.db.commit()
        self.assertEqual(self.sign_in("lager@yb"), "lager@yb")       # no e-mail matches: the username does
        self.assertEqual(self.sign_in("ben@example.de"), "ben02")    # an e-mail that matches still goes first

    def test_one_address_gets_no_extra_tries_from_several_names_of_one_account(self):
        # per-address limit (10) counts per account: username, e-mail and 工号 from one address share it
        for i in range(10):
            with self.assertRaises(HTTPException) as e:
                self.sign_in(("anna01", "anna@example.de", "YB-2026-012")[i % 3], "wrong-password")
            self.assertEqual(e.exception.status_code, 401)
        with self.assertRaises(HTTPException) as e:
            self.sign_in("YB-2026-012")
        self.assertEqual(e.exception.status_code, 429)
        self.assertEqual(self.sign_in("YB-2026-012", ip="10.9.9.9"), "anna01")   # another address: in

    def test_unknown_names_cost_a_password_check_too(self):
        from unittest import mock
        from backend.routers import auth as auth_router
        with mock.patch.object(auth_router, "_burn_password_check", wraps=auth_router._burn_password_check) as burn:
            with self.assertRaises(HTTPException):
                self.sign_in("nobody@example.de")
            self.assertEqual(burn.call_count, 1)
            with self.assertRaises(HTTPException):
                self.sign_in("anna01", "wrong-password")   # a known account: its own hash, no extra work
            self.assertEqual(burn.call_count, 1)

    def test_username_rule(self):
        self.assertEqual(clean_username(" Worker7 "), "worker7")
        for bad in ("ab", "sg_worker1", "new.employee", "a-b-c", "anna 01", "x" * 31, "名字abc", "a@b.de"):
            with self.assertRaises(HTTPException) as e:
                clean_username(bad)
            self.assertEqual(e.exception.status_code, 422, bad)

    def test_default_username_is_the_name_in_plain_letters(self):
        self.assertEqual(from_name("Anna Müller"), "annamueller")
        self.assertEqual(from_name("Şükrü Çelik-Öz"), "suekruecelikoez")   # German ü → ue, as on the ID
        self.assertEqual(default_username(self.db, SimpleNamespace(id=5, name="Jan de Vries")), "jandevries")
        self.db.add(User(username="annamueller", password_hash="x", display_name="x", role="worker"))
        self.db.commit()
        self.assertEqual(default_username(self.db, SimpleNamespace(id=6, name="Anna Müller")), "annamueller2")
        self.assertEqual(default_username(self.db, SimpleNamespace(id=7, name="王小明")), "emp7")
        self.assertEqual(default_username(self.db, SimpleNamespace(id=8, name="")), "emp8")

    def test_one_email_per_person(self):
        with self.assertRaises(HTTPException) as e:
            check_employee_email(self.db, "BEN@example.de")            # Ben's account e-mail
        self.assertEqual(e.exception.status_code, 409)
        anna_record = self.db.query(Employee).filter_by(emp_no="YB-2026-012").one()
        check_employee_email(self.db, "anna@example.de", anna_record)   # her own: fine
        with self.assertRaises(HTTPException):
            check_account_email(self.db, "anna@example.de", self.ben.id)  # Anna's record e-mail on Ben's account
        check_account_email(self.db, "anna@example.de", self.anna.id)     # her own account: fine




class AccountEmailEditTests(unittest.TestCase):
    """用户管理 › 编辑: the e-mail check runs only when the e-mail (or the link) changes, against the record linked by this
    request."""

    def setUp(self):
        login_guard._failures.clear()
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="admin", password_hash="x", display_name="Admin", role="admin", is_active=True)
        self.cem = User(username="cem01", password_hash="x", display_name="Cem", role="worker", is_active=True,
                        email="cem@example.de")
        self.db.add_all([self.admin, self.cem])
        self.db.flush()
        self.record = Employee(emp_no="YB-2026-030", name="Cem", status="active", email="cem@example.de")  # not linked yet
        self.db.add(self.record)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def update(self, **fields):
        from backend.routers.admin import update_user
        from backend.schemas.user import UserUpdate
        return update_user(self.cem.id, UserUpdate(**fields), user=self.admin, db=self.db)

    def test_saving_an_unchanged_email_is_not_blocked(self):
        self.assertEqual(self.update(display_name="Cem K.", email="cem@example.de")["display_name"], "Cem K.")
        # the 用户管理 drawer always sends employee_id (null when unlinked): still not a change
        self.assertEqual(self.update(display_name="Cem K2", email="cem@example.de", employee_id=None)["display_name"], "Cem K2")

    def test_linking_the_record_that_carries_the_same_email(self):
        self.update(email="cem@example.de", employee_id=self.record.id)
        self.assertEqual(self.db.get(Employee, self.record.id).user_id, self.cem.id)

    def test_a_new_email_on_another_persons_record_is_refused(self):
        self.db.add(Employee(emp_no="YB-2026-031", name="Dana", status="active", email="dana@example.de"))
        self.db.commit()
        with self.assertRaises(HTTPException) as e:
            self.update(email="dana@example.de")
        self.assertEqual(e.exception.status_code, 409)


class SeedFallbackLoginTests(unittest.TestCase):
    def test_the_seed_recognises_its_own_fallback_logins(self):
        from backend.seed.init_data import _is_fallback_login
        emp = SimpleNamespace(id=12, name="Test QA")
        for name, role, expected in (("employee_12", "worker", True), ("emp12", "worker", True), ("testqa", "worker", True),
                                     ("testqa3", "worker", True), ("test_ceo", "ceo", False), ("testqa", "admin", False),
                                     ("annamueller", "worker", False)):
            self.assertIs(_is_fallback_login(SimpleNamespace(username=name, role=role), emp), expected, name)


class AddressLimitTests(_AccountsCase):
    """Ever new names from one address: the address-wide cap ends them before any work (and a success elsewhere is not
    affected)."""

    def test_new_names_every_time_reach_the_address_cap(self):
        from unittest import mock
        from backend.routers import auth as auth_router
        with mock.patch.object(login_guard, "MAX_FAILURES_PER_ADDRESS", 5), \
                mock.patch.object(auth_router, "_burn_password_check", wraps=auth_router._burn_password_check) as burn:
            for i in range(5):
                with self.assertRaises(HTTPException) as e:
                    self.sign_in(f"random{i}@example.de", ip="10.7.7.7")
                self.assertEqual(e.exception.status_code, 401)
            with self.assertRaises(HTTPException) as e:
                self.sign_in("random99@example.de", ip="10.7.7.7")
            self.assertEqual(e.exception.status_code, 429)
            self.assertIn("这个网络", e.exception.detail)
            self.assertEqual(burn.call_count, 5)   # the 6th did no password work
            self.assertEqual(self.sign_in("anna01", ip="10.8.8.8"), "anna01")   # another address: unaffected


if __name__ == "__main__":
    unittest.main()
