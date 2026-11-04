"""实施总计划阶段 0 第二批修正一轮，杂项这条线（检查结果 B2-P8、B2-P10）；第三轮的文档这条线（F-P3、issue #128 的五个议题）。
每个检查结果至少一个测试；第二批修正一轮的测试在 HEAD e3fbff1 上失败、改完通过，第三轮的测试在 HEAD ebcb54c 上失败、改完通过：
- B2-P8：邮件附件「file:<id>」和信函一样——HR 以外的人自己上传的文件（例如经理在病假申请上附的 AU），一旦归档成病假条，
  在 HR 以外就不存在（404「附件文件不存在」），发不出去；HR / 管理员和普通附件不变
- B2-P10：总计划 3.1 的每项只有一行「实施状态」，没有一行还停在「第二批进行中」；第二批已上线的复查结果不再列在「还没做」里；
  3.1 末尾有「阶段 0 上线前要做的事」，按 HR、财务、运营 / 现场、IT / 部署分组
- F-P3：只查每项有且只有一行「实施状态」和已修的编号，不查「还没做」的原话；0.3 的调动审批合同修订、0.6 的 B2-P12 写在已修里
- 第三轮：第 2.4 节「多方评审结论（待老板确认）」五个议题；0.1b（做什么 / 验收 / 实施状态）；硬顺序第 4 条的幂等表；2.10 的
  能力表、切换记录、外发任务隔离、矩阵测试；0.7 / 0.8 记下第三轮的 SLA 邮件检查和服务合同开票；文末「律师 / 税务师待确认清单」
  收齐所有 ⚖ 编号"""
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


# ── B2-P10 / F-P3: the plan's implementation status and the go-live list ──────────────────────────────────────────────
# One status line per item: 「- **实施状态**：」, or 「- **实施状态（0.1b）**：」 for a supplement item such as 0.1b, which
# test_p0b2_people_lane.test_018 (heading regex 0\.\d+) reads as part of 0.1 and must not count as a second line of 0.1.
ITEM_HEADING = re.compile(r"\n(?=#### 0\.\d+b? )")
STATUS_LINE = re.compile(r"^- \*\*实施状态(?:（(0\.\d+b?)）)?\*\*：(.*)$", re.M)
PHASE0_ITEMS = ["0.1", "0.1b"] + [f"0.{n}" for n in range(2, 19)]


def phase0_items(plan):
    """{item: block} of §3.1, 0.1b included (the go-live list belongs to the 0.18 block)."""
    section = plan[plan.index("### 3.1 阶段 0"):plan.index("### 3.2 阶段 1")]
    return section, {b.split()[1]: b for b in ITEM_HEADING.split(section)[1:]}


class PlanStatusTests(unittest.TestCase):
    def setUp(self):
        self.section, self.items = phase0_items(PLAN.read_text(encoding="utf-8"))
        self.status = {}
        for item, block in self.items.items():
            lines = STATUS_LINE.findall(block)
            self.assertEqual(len(lines), 1, f"{item}: exactly one 实施状态 line")
            named, text = lines[0]
            self.assertIn(named, ("", item), item)   # a named status line names its own item
            self.status[item] = text

    def parts(self, item):
        """(shipped, not done) of an item's status line — the not-done part may be empty, its wording is not checked."""
        shipped, _sep, open_ = self.status[item].partition("还没做——")
        return shipped, open_

    def test_fp3_one_status_line_per_item(self):
        """F-P3: the structure only — every item of 3.1 (0.1b included) has exactly one status line (checked in setUp)."""
        self.assertEqual(list(self.items), PHASE0_ITEMS)
        self.assertTrue(all(self.status[item].strip() for item in PHASE0_ITEMS))

    def test_b2p10_no_status_line_is_left_in_progress(self):
        for item, line in self.status.items():
            for placeholder in ("第二批进行中", "in progress", "完成后由主会话更新"):   # the HEAD placeholder of batch 2
                self.assertNotIn(placeholder, line, item)
            if item == "0.1b":   # added in round 3: in progress until it ships, then 已上线 — either is fine
                self.assertTrue("进行中" in line or "已上线" in line, line)
            else:
                self.assertIn("已上线", line, item)

    def test_b2p10_batch2_results_are_not_listed_as_open(self):
        """0.2 / 0.15 (and 0.1, 0.5, 0.10, 0.13) still listed R-P4, R-P1, R-P2 … as not done although they shipped."""
        for item, ids in {"0.1": ["R-M1"], "0.2": ["R-P4"], "0.5": ["R-P5"], "0.10": ["R-M10", "R-W1", "R-P6"],
                          "0.13": ["R-P7"], "0.15": ["R-P1", "R-P2"]}.items():
            shipped, open_ = self.parts(item)
            for rid in ids:
                self.assertNotIn(rid, open_, item)
                self.assertIn(rid, shipped, item)
            self.assertIn("第二批已上线", shipped, item)

    def test_b2p10_fix_round_findings_are_named_as_fixed(self):
        fixed = {"0.1": ["B2-M4", "B2-M7"], "0.3": ["B2-P1", "B2-P3", "B2-P6", "_amend_contract"], "0.4": ["B2-P5"],
                 "0.6": ["B2-P2", "B2-M3", "B2-P4", "B2-P7", "B2-P11", "B2-M5", "B2-P12"],
                 "0.12": ["B2-I2", "B2-I3", "B2-I4", "B2-I5", "B2-I6", "B2-I7"], "0.14": ["B2-M1", "B2-M2", "B2-I1", "B2-M6"],
                 "0.15": ["B2-P8"], "0.18": ["B2-P10", "F-P3"]}
        for item, ids in fixed.items():
            shipped, _open = self.parts(item)
            self.assertIn("第二批修正一轮已修——", shipped, item)
            for fid in ids:
                self.assertIn(fid, shipped, item)

    def test_fp3_fixed_paths_are_not_listed_as_open(self):
        """F-P3: on ebcb54c 0.3 still listed the transfer revision (staff_changes._amend_contract) and 0.6 B2-P12 under
        「还没做」 although both were fixed (TransferRevisionPath, RematchSiteOfTheDayTests)."""
        self.assertNotIn("_amend_contract", self.parts("0.3")[1])
        self.assertNotIn("B2-P12", self.parts("0.6")[1])
        self.assertNotIn("调动审批", self.section.split("#### 阶段 0 上线前要做的事", 1)[1].split("\n---", 1)[0])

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


# ── round 3, docs lane: issue #128 conclusions, 0.1b, 2.0 / hard order 4, 2.10, the ⚖ appendix ─────────────────────
REVIEW = "### 2.4 多方评审结论（待老板确认）"
APPENDIX = "## 附录：律师 / 税务师待确认清单"


def between(text, start, end):
    """The text from ``start`` (included) up to the next ``end`` after it, or to the end of the text."""
    head = text[text.index(start):]
    cut = head.find(end, len(start))
    return head if cut < 0 else head[:cut]


class RoundThreePlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = PLAN.read_text(encoding="utf-8")
        self.section, self.items = phase0_items(self.plan)

    def item(self, heading_start, end="\n#### "):
        return between(self.plan, heading_start, end)

    def topic(self, n):
        return between(self.review(), f"#### 议题 {n}：", "\n#### ")

    def review(self):
        self.assertIn(REVIEW, self.plan)
        return between(self.plan, REVIEW, "\n## ")

    def test_review_section_sits_in_the_decisions_and_waits_for_the_owner(self):
        self.assertLess(self.plan.index("## 2. 决定一览"), self.plan.index(REVIEW))
        self.assertLess(self.plan.index(REVIEW), self.plan.index("## 3. 合并后的分阶段计划"))
        review = self.review()
        self.assertIn("issue #128", review)
        self.assertIn("待老板确认", review)
        self.assertEqual(re.findall(r"^#### 议题 (\d)：", review, re.M), ["1", "2", "3", "4", "5"])

    def test_topic1_floor_pay_first(self):
        t = self.topic(1)
        for must in ("0.1b", "工资条层", "Timesheet", "floor", "excess", "（行 ID, floor | excess）", "max(0, 计件总额 − 已发保底)",
                     "不倒扣", "工时缺失", "截止日前 5 天", "§ 17 MiLoG", "§ 2a SchwarzArbG", "⚖1"):
            self.assertIn(must, t, must)

    def test_topic2_idempotency_table(self):
        t = self.topic(2)
        for must in ("`ingest_event_keys`", "（来源实例 / 租户, 来源事件 ID）", "payload 哈希", "同一个 ID、同一个哈希",
                     "同一个 ID、不同哈希", "人工更正", "发件箱", "UUID", "冲突报告", "2.0", "2.1 / 2.2", "硬顺序第 4 条"):
            self.assertIn(must, t, must)

    def test_topic3_shared_site_two_placements(self):
        t = self.topic(3)
        for must in ("必须点一次确认", "换包", "班组长日结确认", "WMS 任务的甲方", "待归属", "3.1", "K2 不收紧", "两家甲方",
                     "日报", "Weisungsrecht", "⚖4", "2.15", "不会多开"):
            self.assertIn(must, t, must)

    def test_topic4_split_billing_thresholds(self):
        t = self.topic(4)
        for must in ("服务证明登记为已发出，就能开票", "贷记单", "不挡开票", "异议期", "§ 307 BGB", "⚖5",
                     "Abnahme verlangt — Frist bis", "送达", "§ 640 Abs. 2 BGB", "Teilabnahme", "§ 632a BGB",
                     "Abschlagszahlung", "⚖6", "不会多开"):
            self.assertIn(must, t, must)

    def test_topic5_order_intake_and_daily_reconciliation(self):
        t = self.topic(5)
        order = [t.index(s) for s in ("CSV", "SFTP", "API")]
        self.assertEqual(order, sorted(order))   # CSV → SFTP → API
        for must in ("版本号", "校验报告", "工单文件通道", "邮件附件解析只做辅助入口", "预览或隔离区", "（来源订单 ID, 仓库 / 租户）",
                     "新增", "取消", "变更", "重复", "缺失", "字段差异", "我方事件", "来源快照"):
            self.assertIn(must, t, must)

    def test_01b_item_between_01_and_02_with_what_acceptance_status(self):
        heading = "#### 0.1b 计件行先发保底工资"
        self.assertLess(self.plan.index("#### 0.1 工资只看工人"), self.plan.index(heading))
        self.assertLess(self.plan.index(heading), self.plan.index("#### 0.2 派遣工资下限"))
        block = self.items["0.1b"]
        for must in ("- **做什么**：", "- **验收**：", "工资条层", "（行 ID, floor | excess）", "工时缺失", "截止日前 5 天",
                     "不倒扣", "`labor_law.minimum_wage_floor`", "LODAS", "流程块"):
            self.assertIn(must, block, must)
        self.assertEqual(STATUS_LINE.findall(block)[0][0], "0.1b")
        self.assertIn("0.1b", self.items["0.1"])   # 0.1 points to the supplement

    def test_hard_order_4_puts_the_idempotency_table_before_21_22(self):
        rule = next(l for l in self.plan.splitlines() if l.startswith("4. 0.12 HR 规范化"))
        steps = [rule.index(s) for s in ("0.12", "`ingest_event_keys`", "2.1 / 2.2", "3.1")]
        self.assertEqual(steps, sorted(steps))
        item = self.item("#### 2.0 接入幂等表 `ingest_event_keys`")
        for must in ("- **做什么**：", "- **验收**：", "UUID", "冲突报告", "人工更正", "SQLite 和 PostgreSQL"):
            self.assertIn(must, item, must)
        self.assertLess(self.plan.index("#### 2.0 接入幂等表"), self.plan.index("#### 2.1 公共工号模块"))
        self.assertIn("2.0", self.item("#### 2.1 公共工号模块").split("- **做什么**")[0])
        self.assertIn("2.0", self.item("#### 2.2 WMS 里一个工号只有一个工人账号").split("- **做什么**")[0])

    def test_210_capabilities_mode_change_quarantine_matrix(self):
        item = self.item("#### 2.10 WMS 路由功能表和菜单")
        caps = re.findall(r"^\s*\| `([a-z_]+)` \|", item, re.M)
        self.assertEqual(caps, ["seller_billing", "seller_webhook", "shop_sync", "carrier_label_purchase", "stock_write",
                                "hr_work_event"])
        hr_row = next(l for l in item.splitlines() if "| `hr_work_event` |" in l)
        self.assertIn("独立", hr_row)
        for must in ("from", "to", "effective_at", "by", "`quarantined`", "不自动重放", "矩阵测试", "停用的租户", "d0679b2",
                     "require_own_stock"):
            self.assertIn(must, item, must)

    def test_round3_in_progress_recorded_on_07_and_08(self):
        """The Dienst billing change (0.8) and the SLA mail check (0.7) are named as round-3 work — not their wording."""
        status = {k: STATUS_LINE.findall(v)[0][1] for k, v in self.items.items()}
        self.assertIn("第三轮", status["0.8"])
        self.assertIn("服务证明", status["0.8"])
        self.assertIn("第三轮", status["0.7"])
        self.assertIn("邮件正文", status["0.7"])

    def test_appendix_collects_every_scale_item(self):
        self.assertIn(APPENDIX, self.plan)
        body, appendix = self.plan.split(APPENDIX, 1)
        rows = [l for l in appendix.splitlines() if l.startswith("| ⚖")]
        self.assertTrue(rows)
        ids = []
        for row in rows:
            cells = [c.strip() for c in row.strip().strip("|").split("|")]
            self.assertEqual(len(cells), 5, row)            # 编号 | 项 | 要确认的问题 | 谁 | 等它的代码
            self.assertTrue(all(cells), row)
            self.assertTrue("律师" in cells[3] or "税务师" in cells[3], row)
            ids.append(cells[0])
        self.assertEqual(len(ids), len(set(ids)))           # one row per ⚖ item
        self.assertEqual(set(ids), {f"⚖{n}" for n in re.findall(r"⚖(\d+)", body)})   # every ⚖ of the plan is listed
        self.assertIn("| 编号 | 项 | 要确认的问题 | 谁 | 等它的代码 |", appendix)
        self.assertEqual(set(re.findall(r"⚖\d+", self.review())), set(ids))   # each comes from a §2.4 conclusion


if __name__ == "__main__":
    unittest.main()
