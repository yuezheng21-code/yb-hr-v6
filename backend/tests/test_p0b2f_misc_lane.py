"""实施总计划阶段 0 第二批修正一轮，杂项这条线（检查结果 B2-P8、B2-P10）。
每个检查结果至少一个测试；每个测试在 HEAD e3fbff1 上失败、改完通过：
- B2-P8：邮件附件「file:<id>」和信函一样——HR 以外的人自己上传的文件（例如经理在病假申请上附的 AU），一旦归档成病假条，
  在 HR 以外就不存在（404「附件文件不存在」），发不出去；HR / 管理员和普通附件不变
- B2-P10：总计划 3.1 的每项只有一行「实施状态」，没有一行还停在「进行中」；第二批已上线的复查结果不再列在「还没做」里；
  3.1 末尾有「阶段 0 上线前要做的事」，按 HR、财务、运营 / 现场、IT / 部署分组"""
import asyncio
import io
import json
import re
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.datastructures import Headers, UploadFile

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.mail import OutboundMail
from backend.models.personnel import EmployeeContract, EmployeeDocument, FileBlob
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import mail as MAIL
from backend.routers import personnel as P
from backend.services import mail_service as MS

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "docs" / "实施总计划_打卡人员与WMS.md"
AU_BYTES = b"%PDF-1.4 AU-BYTES"
MGR_PERMS = ["employees.read", "personnel.read", "personnel.request", "personnel.approve", "changes.read", "hr.roster.read"]


def status_of(code):
    try:
        code()
    except HTTPException as exc:
        return exc.status_code, exc.detail
    return 200, None


# ── B2-P8: a sick note never leaves HR as an e-mail attachment 'file:<id>' ────────────────────────────────────────────
class MailFileSickNoteTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add(Warehouse(code="UNA", name="Unna", status="active"))
        self.emp = Employee(emp_no="E1", name="Max Muster", status="active", source_type="own", primary_warehouse="UNA")
        self.db.add(self.emp)
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin", is_active=True)
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr", is_active=True)
        self.db.add_all([self.admin, self.hr])
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.emp.id, contract_no="C1", contract_type="unbefristet",
                                     start_date=date(2026, 1, 1), hourly_rate=15.0, status="active"))
        self.db.commit()
        # the site manager of UNA: requests the leave and uploads its attachment, so the FileBlob is "theirs"
        self.mgr = SimpleNamespace(id=None, username="mgr", display_name="Mgr Una", role="mgr", permissions=json.dumps(MGR_PERMS),
                                   bound_supplier_id=None, bound_warehouse="UNA", bound_biz_line=None, bound_zone=None)
        self.ops = MAIL.create_account(MAIL.AccountIn(name="运营邮箱", address="ops@yuanbo.example", owner_dept="ops",
                                                      smtp_host="smtp.example.com"), self.admin, self.db)
        sick = P._request_approval(self.db, self.emp, "leave", {"leave_type": "krank", "start_date": "2026-12-07",
                                                                "end_date": "2026-12-09", "days": 3}, self.mgr)
        vacation = P._request_approval(self.db, self.emp, "leave", {"leave_type": "urlaub", "start_date": "2026-12-21",
                                                                    "end_date": "2026-12-23", "days": 3}, self.mgr)
        self.db.commit()
        self.au = self.upload(sick.id, AU_BYTES, "AU.pdf")
        self.plan = self.upload(vacation.id, b"%PDF-1.4 URLAUBSPLAN", "Urlaubsplan.pdf")

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def upload(self, approval_id, data, name):
        """The manager's own attachment on the leave request (POST /personnel/approvals/{id}/attachments)."""
        up = UploadFile(io.BytesIO(data), filename=name, headers=Headers({"content-type": "application/pdf"}))
        doc = asyncio.run(P.upload_approval_attachment(approval_id, up, None, name, None, self.mgr, self.db))
        blob = self.db.get(FileBlob, self.db.get(EmployeeDocument, doc["id"]).file_id)
        self.assertEqual(blob.uploaded_by, "Mgr Una")   # the bare-upload ownership rule of _owned_file lets the manager in
        return blob

    def send(self, user, blob):
        with mock.patch.object(MS, "smtp_send") as smtp:
            result = status_of(lambda: MAIL.send(MAIL.SendIn(account_id=self.ops["id"], to=["max@example.com"], subject="AU",
                                                             body="Anbei", attachments=[f"file:{blob.id}"]), user, self.db))
        return result, smtp.call_count

    def test_b2p8_manager_cannot_mail_out_the_sick_note_they_uploaded(self):
        """Checker B2-P8: on HEAD _attachment_bytes returned the AU bytes and the mail went out."""
        self.assertEqual(status_of(lambda: MAIL._attachment_bytes(self.db, self.mgr, f"file:{self.au.id}")), (404, "附件文件不存在"))
        (code, detail), smtp_calls = self.send(self.mgr, self.au)
        self.assertEqual((code, detail, smtp_calls), (404, "附件文件不存在", 0))
        self.assertEqual(self.db.scalars(select(OutboundMail)).all(), [])   # nothing recorded as sent either

    def test_b2p8_mail_and_letter_answer_the_same(self):
        """The letter route already refused this file (R-P1); the mail route now gives the same answer."""
        letter = lambda: MAIL.create_letter(MAIL.LetterIn(recipient_name="Max Muster", recipient_address="Musterstr. 1\n12345 Unna",  # noqa: E731
                                                          subject="AU", kind="standard", attachment=f"file:{self.au.id}"),
                                            self.mgr, self.db)
        self.assertEqual(status_of(letter), status_of(lambda: MAIL._attachment_bytes(self.db, self.mgr, f"file:{self.au.id}")))

    def test_b2p8_hr_and_ordinary_attachments_unchanged(self):
        # admin may attach any stored file, the sick note included (HR side)
        name, data, _mime, meta = MAIL._attachment_bytes(self.db, self.admin, f"file:{self.au.id}")
        self.assertEqual((data, meta["file_id"]), (AU_BYTES, self.au.id))
        # the manager's own non-sick attachment still goes out
        (code, _detail), smtp_calls = self.send(self.mgr, self.plan)
        self.assertEqual((code, smtp_calls), (200, 1))
        row = self.db.scalar(select(OutboundMail))
        self.assertEqual(json.loads(row.attachments_json)[0]["file_id"], self.plan.id)
        # a file HR neither uploaded nor received stays 403 for HR (ownership rule unchanged)
        self.assertEqual(status_of(lambda: MAIL._attachment_bytes(self.db, self.hr, f"file:{self.plan.id}"))[0], 403)


# ── B2-P10: the plan's implementation status and the go-live list ─────────────────────────────────────────────────────
class PlanStatusTests(unittest.TestCase):
    def setUp(self):
        plan = PLAN.read_text(encoding="utf-8")
        self.section = plan[plan.index("### 3.1 阶段 0"):plan.index("### 3.2 阶段 1")]
        blocks = re.split(r"\n(?=#### 0\.\d+ )", self.section)[1:]
        self.status = {b.split()[1]: b.split("- **实施状态**：")[1].split("\n")[0] for b in blocks}

    def open_part(self, item):
        """The text after 「还没做——」 of an item's status line."""
        line = self.status[item]
        self.assertIn("还没做——", line, item)
        return line.split("还没做——", 1)[1]

    def test_b2p10_no_status_line_is_left_in_progress(self):
        self.assertEqual(sorted(self.status, key=lambda k: int(k.split(".")[1])), [f"0.{n}" for n in range(1, 19)])
        for item, line in self.status.items():
            for placeholder in ("第二批进行中", "in progress", "完成后由主会话更新"):   # the HEAD placeholder of batch 2
                self.assertNotIn(placeholder, line, item)
            self.assertIn("已上线", line, item)

    def test_b2p10_batch2_results_are_not_listed_as_open(self):
        """0.2 / 0.15 (and 0.1, 0.5, 0.10, 0.13) still listed R-P4, R-P1, R-P2 … as not done although they shipped."""
        for item, ids in {"0.1": ["R-M1"], "0.2": ["R-P4"], "0.5": ["R-P5"], "0.10": ["R-M10", "R-W1", "R-P6"],
                          "0.13": ["R-P7"], "0.15": ["R-P1", "R-P2"]}.items():
            shipped, open_ = self.status[item].split("还没做——", 1)
            for rid in ids:
                self.assertNotIn(rid, open_, item)
                self.assertIn(rid, shipped, item)
            self.assertIn("第二批已上线", shipped, item)

    def test_b2p10_fix_round_findings_and_later_items_are_named(self):
        fixed = {"0.1": ["B2-M4", "B2-M7"], "0.3": ["B2-P1", "B2-P3", "B2-P6"], "0.4": ["B2-P5"],
                 "0.6": ["B2-P2", "B2-M3", "B2-P4", "B2-P7", "B2-P11", "B2-M5"],
                 "0.12": ["B2-I2", "B2-I3", "B2-I4", "B2-I5", "B2-I6", "B2-I7"], "0.14": ["B2-M1", "B2-M2", "B2-I1", "B2-M6"],
                 "0.15": ["B2-P8"], "0.18": ["B2-P10"]}
        for item, ids in fixed.items():
            shipped = self.status[item].split("还没做——", 1)[0]
            self.assertIn("第二批修正一轮已修——", shipped, item)
            for fid in ids:
                self.assertIn(fid, shipped, item)
        # deliberately left for later items, each named where it waits
        self.assertIn("第 4、5 步等清单清空", self.open_part("0.6"))
        self.assertIn("2.6", self.open_part("0.6"))
        self.assertIn("B2-P12", self.open_part("0.6"))
        self.assertIn("2.1、2.2", self.open_part("0.12"))
        self.assertIn("2.6", self.open_part("0.12"))
        self.assertIn("人工核查 (a)–(f)", self.open_part("0.17"))
        self.assertIn("6.5", self.open_part("0.16"))
        self.assertIn("staff_changes._amend_contract", self.open_part("0.3"))

    def test_b2p10_go_live_list_grouped_one_line_each(self):
        self.assertIn("#### 阶段 0 上线前要做的事", self.section)
        todo = self.section.split("#### 阶段 0 上线前要做的事", 1)[1].split("\n---", 1)[0]
        groups = re.split(r"\n\*\*(HR|财务|运营 / 现场|IT / 部署)\*\*\n", todo)
        self.assertEqual(groups[1::2], ["HR", "财务", "运营 / 现场", "IT / 部署"])
        lines = []
        for body in groups[2::2]:
            items = [l for l in body.strip().splitlines() if l.strip()]
            self.assertTrue(items)
            self.assertTrue(all(l.startswith("- ") for l in items), items)   # one line per action
            lines += items
        self.assertEqual(len(lines), len(set(lines)))                           # no duplicates
        text = "\n".join(lines)
        for must in ("现有驻场违规清单", "进场与待归属", "只凭驻场进场", "政策变更", "是员工姓名", "工号写法清单", "客户账号范围",
                     "零计件与待归属", "截止日确认", "PNR", "税务师", "交付证明", "重新匹配", "补录", "mode_switch_report.py",
                     "WMS_ALLOW_STOCK", "add-check", "0.17"):
            self.assertIn(must, text, must)
        self.assertNotIn("- **实施状态**：", todo)


if __name__ == "__main__":
    unittest.main()
