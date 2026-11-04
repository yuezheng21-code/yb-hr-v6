"""登录名 (services/login_id, 2026-11-04): usernames are letters and digits only; login takes the username in any case
or an e-mail (the account's, else the employee record's); an ambiguous e-mail signs nobody in; the 工号 is not a login
name (docs/工号与人员管理底层逻辑.md 2.4); an account HR does not name is named after the person."""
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


class LoginIdTests(unittest.TestCase):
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

    def test_username_any_case_and_spaces(self):
        self.assertEqual(self.sign_in("Anna01"), "anna01")       # a phone capitalises the first letter
        self.assertEqual(self.sign_in("  ANNA01 "), "anna01")
        self.assertEqual(self.sign_in("sg_worker9"), "sg_worker9")  # names made before the rule keep working

    def test_emp_no_is_not_a_login_name(self):
        for typed in ("YB-2026-012", "yb2026012"):
            self.assertIsNone(find_account(self.db, typed), typed)

    def test_email_of_account_or_employee_record(self):
        self.assertEqual(self.sign_in("Ben@Example.de"), "ben02")     # 用户管理 e-mail
        self.assertEqual(self.sign_in("anna@example.de"), "anna01")   # 员工档案 e-mail

    def test_wrong_password_and_unknown_are_the_same_answer(self):
        for name, pw in (("anna@example.de", "wrong-password"), ("nobody@example.de", PASSWORD), ("YB-2026-012", PASSWORD)):
            with self.assertRaises(HTTPException) as e:
                self.sign_in(name, pw)
            self.assertEqual((e.exception.status_code, e.exception.detail), (401, "用户名或密码错误"))

    def test_lockout_counts_per_account_whichever_name_is_typed(self):
        # 35 failures from 35 addresses (under the per-address limit), half by username, half by e-mail: the account limit
        for i in range(35):
            with self.assertRaises(HTTPException):
                self.sign_in("Anna01" if i % 2 else "anna@example.de", "wrong-password", ip=f"10.0.0.{i + 1}")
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


if __name__ == "__main__":
    unittest.main()
