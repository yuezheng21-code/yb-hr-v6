"""阶段 0 第四轮（计费线，只修复查发现）：R3-M2、R3-M3、R3-M7、R3-M8、R3-M9、R3-M6 / R3-P10（计费一半）。

一个发现至少一个测试，每个测试在 33382e9 上失败、改完通过：
· R3-M2：发票编辑时，描述为空的行、客户端送来的 advance_deduction 行会被丢掉，它们不能「认领」工作包，也不能按描述占掉
  已存的工作包行；只按描述配上另一条已存行、自己并不带这个工作包的行也不算认领。派遣行改字后照样带着工作包，Yuan Bo 开票 → 409。
· R3-M3：WMS 推来的柜记录，和现场已有的（没驳回的）同仓、同柜、同日、同装卸方向的记录重复时，不再建第二条；返回里写明已有的
  柜记录号和补组员的入口；现场那一行工资照样自动确认。
· R3-M7：没有派遣许可的公司开票，Leiharbeit / Zeitarbeit / Arbeitnehmerverleih / Personalleasing / Gestellung von Lagerpersonal 等
  写法也拒（409）；Rental 579 不受影响；Staplerverleih、Kfz-Gestellung、Teilzeitarbeit 这类不是派遣的写法不拒。
· R3-M8：已拆分柜记录的重复提示不再叫人去「工时」里驳回已入账的行，而是：没入账的在「工时」里驳回，已入账的请 HR 走工资更正。
· R3-M9：下载的 PDF / Markdown 只写「innerhalb von N Werktagen … nach Zugang」，不写日期；只有系统发出的那一份（邮件正文和附件
  PDF，当天登记交付证明）写「Frist bis …」/「Einwandfrist bis …」，日期和交付证明的期限一致。
· R3-M6 / R3-P10：计费线的文件里不写模型或厂商的名字（称「外部复核者」）。
日期固定，不依赖今天。"""
import codecs
import json
import re
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import func, select

from backend.models.container import ContainerRecord
from backend.models.domain import DeliveryProof
from backend.models.finance import Invoice
from backend.models.mail import OutboundMail
from backend.models.operation import IngestSource
from backend.models.personnel import FileBlob
from backend.models.timesheet import Timesheet
from backend.routers import containers as CT
from backend.routers import external as X
from backend.routers import finance as F
from backend.routers import sla as SLA
from backend.routers.operations import _hash_key
from backend.schemas.container import ContainerCreate
from backend.services import pay_gate
from backend.services.delivery_proofs import proof_dict
from backend.tests import test_billing_gate_per_model as G08
from backend.tests import test_p0_14_money_small as M
from backend.tests import test_p0r3_billing_lane as R3

ROOT = Path(__file__).resolve().parents[2]
SENT = R3.SENT          # Monday 02.11.2026; 5 Werktage → Frist bis 07.11.2026
DAY = date(2026, 9, 3)
KEY = "wms-container-key-r3m3"


def _issue(case, inv):
    with mock.patch.object(F, "invoice_pdf", return_value=b"%PDF"), mock.patch.object(F, "store_bytes") as sb:
        sb.return_value.id = 1
        return F.issue_invoice(inv.id, date(2026, 10, 2), case.fin, case.db)


# ── R3-M2：被丢掉的行不能认领工作包 ──────────────────────────────────────────────────────────────────────────────
@R3._own_tests_only
class DroppedLinesClaimNoPackageTests(R3.InvoiceLineMatchTests):
    def assert_refused_with_the_package(self, inv, aueg):
        after = self.lines(inv)
        self.assertEqual([(x["description"], x.get("work_package_id"), x.get("package_no")) for x in after
                          if x["description"] == "Lagerpersonal Oktober"],
                         [("Lagerpersonal Oktober", aueg.id, "R579-AUEG")])
        with self.assertRaises(HTTPException) as cm:
            self.issue(inv)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("R579-AUEG", cm.exception.detail)
        self.assertIn("Rental 579 GmbH", cm.exception.detail)
        self.db.rollback()
        self.assertEqual(self.db.get(Invoice, inv.id).status, "draft")

    def test_an_empty_or_advance_deduction_line_naming_the_package_does_not_strip_it(self):
        """复查探针：派遣行去掉 keys 改字，再加一行空描述或 advance_deduction 的行写上这个工作包 → 以前派遣行丢了工作包，Yuan Bo 开出。"""
        self.complete_companies()
        aueg = self.package("aueg", entity=self.r579, no="R579-AUEG")
        extras = ({"description": "", "qty": 0, "unit": "", "unit_price": 0},
                  {"description": "x", "qty": 0, "unit": "", "unit_price": 0, "source": "advance_deduction"},
                  # an advance_deduction line with the stored line's own text: it must not take that line by description
                  {"description": "Leistung R579-AUEG", "qty": 0, "unit": "", "unit_price": 0, "source": "advance_deduction"})
        for extra in extras:
            inv = self.draft(self.yb, [aueg])
            l = self.lines(inv)[0]
            bare = {k: l[k] for k in ("qty", "unit", "unit_price", "source")}
            F.update_invoice(inv.id, F.InvoiceUpdate(lines=[{**bare, "description": "Lagerpersonal Oktober"},
                                                           {**extra, "work_package_id": aueg.id}]), self.fin, self.db)
            self.assertEqual(len(self.lines(inv)), 1, extra)   # the empty / advance line is dropped as before
            self.assert_refused_with_the_package(inv, aueg)

    def test_a_line_naming_the_package_but_matched_to_another_stored_line_does_not_claim_it(self):
        """一行写着派遣工作包、文字却是兜底行原来的文字：它配上的是兜底行（不带派遣包），不能因此让改了字的派遣行丢包。"""
        self.complete_companies()
        aueg = self.package("aueg", entity=self.r579, no="R579-AUEG")
        inv = self.fallback_draft(aueg)
        l = self.lines(inv)
        bare = {k: l[0][k] for k in ("qty", "unit", "unit_price", "source")}
        F.update_invoice(inv.id, F.InvoiceUpdate(lines=[{**bare, "description": "Lagerpersonal Oktober"},
                                                       {**l[1], "work_package_id": aueg.id}]), self.fin, self.db)
        first, second = self.lines(inv)
        self.assertIsNone(second.get("work_package_id"))      # the fallback line stays without a package
        self.assertEqual(second["price_source"], "warehouse_rate")
        self.assert_refused_with_the_package(inv, aueg)

    def test_a_kept_line_sending_the_package_back_still_claims_it(self):
        """对照（F-M3 不倒退）：真正送回工作包的行认领它，另一条没有 keys 的手工行不会再按位置拿到这个包。"""
        self.complete_companies()
        aueg = self.package("aueg", entity=self.r579, no="R579-AUEG")
        inv = self.draft(self.yb, [aueg])
        l = self.lines(inv)[0]
        F.update_invoice(inv.id, F.InvoiceUpdate(lines=[{"description": "Zuschlag", "qty": 10, "unit": "Std.", "unit_price": 30.0},
                                                       {**l, "description": "AÜ Oktober neu"}]), self.fin, self.db)
        first, second = self.lines(inv)
        self.assertIsNone(first.get("work_package_id"))
        self.assertEqual(second["work_package_id"], aueg.id)


# ── R3-M7：更多派遣写法 ─────────────────────────────────────────────────────────────────────────────────────────
@R3._own_tests_only
class MoreLeasingWordsTests(M.InvoiceCompanyTests):
    LEASING = ("Leiharbeit Lager W1 Oktober", "Leiharbeitnehmer Oktober", "Zeitarbeit Oktober", "Arbeitnehmerverleih Oktober",
               "Personalverleih Oktober", "Arbeitskräfteverleih", "Personalleasing Oktober", "Personal-Leasing Oktober",
               "Mitarbeiterleasing", "Gestellung von Lagerpersonal", "Verleih von 3 Lagerhelfern",
               "Arbeitskraeftegestellung", "A.Ü.G.-Leistung")
    NOT_LEASING = ("Staplerverleih Oktober", "Kfz-Gestellung", "Teilzeitarbeit Lager", "Gestellung eines Gabelstaplers",
                   "Verleih von Paletten", "Werkleistung Lager W1 Oktober", "Lagerdienstleistungen August",
                   "Personalkosten Leasingfahrzeug")

    def line(self, text):
        return {"description": text, "qty": 10, "unit": "Std.", "unit_price": 30.0, "source": "manual"}

    def test_each_leasing_word_is_refused_for_yuan_bo_and_fine_for_rental_579(self):
        self.complete_companies()
        y_inv = Invoice(entity_id=self.yb.id, customer_id=self.customer.id)
        r_inv = Invoice(entity_id=self.r579.id, customer_id=self.customer.id)
        for text in self.LEASING:
            problems = F._line_contract_problems(self.db, y_inv, [self.line(text)])
            self.assertEqual(len(problems), 1, text)
            self.assertIn("没有派遣许可", problems[0])
            self.assertEqual(F._line_contract_problems(self.db, r_inv, [self.line(text)]), [], text)
        for text in self.NOT_LEASING:
            self.assertEqual(F._line_contract_problems(self.db, y_inv, [self.line(text)]), [], text)

    def test_issuing_a_yuan_bo_invoice_worded_as_leiharbeit_is_refused(self):
        self.complete_companies()
        aueg = self.package("aueg", entity=self.r579, no="R579-AUEG")
        inv = self.draft(self.yb, [aueg])
        for text in ("Leiharbeit Lager W1 Oktober", "Gestellung von Lagerpersonal"):
            F.update_invoice(inv.id, F.InvoiceUpdate(lines=[{**self.line(text), "qty": 10.25}]), self.fin, self.db)
            self.assertIsNone(json.loads(self.db.get(Invoice, inv.id).lines)[0].get("work_package_id"))
            with self.assertRaises(HTTPException) as cm:
                _issue(self, inv)
            self.assertEqual(cm.exception.status_code, 409, text)
            self.assertIn("没有派遣许可", cm.exception.detail)
            self.db.rollback()
        self.assertEqual(self.db.get(Invoice, inv.id).status, "draft")


# ── R3-M3 / R3-M8：WMS 推来的重复柜记录、已拆分记录的提示 ───────────────────────────────────────────────────────────
class ContainerTwinTests(M.Base014):
    def setUp(self):
        super().setUp()
        self.db.add(IngestSource(name="WMS W1", system="wms", key_prefix="k", key_hash=_hash_key(KEY),
                                 default_warehouse="W1", enabled=True, scopes="containers:write"))
        self.db.commit()

    def body(self, workers):
        return ContainerCreate(container_no="MSKU5555555", work_date=DAY, warehouse_code="W1",
                               worker_ids=json.dumps(workers), group_size=max(len(workers), 1), group_pay=80.0,
                               start_time="08:00", load_type="unload")

    def site_record_split_and_booked(self):
        cn = CT.create_container(self.body([self.emp.id]), self.admin, self.db)
        CT.approve_container(cn.id, CT.ContainerApproveIn(end_time="12:00"), self.admin, self.db)
        CT.split_to_timesheets(cn.id, self.admin, self.db)
        rows = self.db.scalars(select(Timesheet).where(Timesheet.container_no == "MSKU5555555")).all()
        for t in rows:
            t.approval_status = "booked"   # finance booked the split row
        self.db.commit()
        return self.db.get(ContainerRecord, cn.id), rows

    def push(self, ext="wms-1", container_no=" msku5555555 ", day=DAY, load_type="unload", workers=("op-unknown",)):
        return X.push_containers(payload={"records": [{"external_id": ext, "container_no": container_no,
                                                       "work_date": day.isoformat(), "load_type": load_type,
                                                       "start_time": "08:00", "end_time": "12:00", "workers": list(workers)}]},
                                 x_api_key=KEY, dry_run=False, db=self.db)

    def payable(self):
        return set(self.db.scalars(select(Timesheet.id).where(pay_gate.pay_verified_condition())).all())

    def records(self):
        return self.db.scalar(select(func.count()).select_from(ContainerRecord))

    def test_a_wms_push_of_a_container_the_site_recorded_creates_no_second_record(self):
        """复查探针：现场的记录已确认、已拆分、工时已入账（自动确认可发）；之后 WMS 再推同一个柜（没认出组员）
        → 以前建了第二条待完成记录，现场组员的柜工资不再自动确认，只发保底。"""
        site, (row,) = self.site_record_split_and_booked()
        self.assertIn(row.id, self.payable())
        out = self.push()
        self.assertEqual((out["created"], out["updated"]), (0, 0))
        self.assertEqual(self.records(), 1)
        self.assertEqual(len(out["errors"]), 1)
        err = out["errors"][0]
        self.assertEqual((err["row"], err["existing_cn_no"]), (1, site.cn_no))
        self.assertIn(site.cn_no, err["error"])
        self.assertIn("只能有一条柜记录", err["error"])
        self.assertIn(row.id, self.payable())                    # the site crew's container pay stays auto-confirmed
        self.assertEqual(pay_gate.source_gaps(self.db, [row]), {row.id: []})
        # pushing again changes nothing (no record is created on a later push either)
        self.assertEqual(self.push()["created"], 0)
        self.assertEqual(self.records(), 1)

    def test_a_pending_site_record_is_named_with_the_crew_entry_and_not_doubled(self):
        site = CT.create_container(self.body([self.emp.id]), self.admin, self.db)
        out = self.push(ext="wms-2")
        self.assertEqual((out["created"], self.records()), (0, 1))
        self.assertEqual(out["errors"][0]["existing_cn_no"], site.cn_no)
        self.assertIn("改人员 / 组薪", out["errors"][0]["error"])

    def test_a_pending_wms_record_is_not_moved_onto_the_key_of_a_site_record(self):
        site = CT.create_container(self.body([self.emp.id]), self.admin, self.db)
        out = self.push(ext="wms-3", container_no="TGHU1111111")
        self.assertEqual(out["created"], 1)
        mine = self.db.scalar(select(ContainerRecord).where(ContainerRecord.container_no == "TGHU1111111"))
        out = self.push(ext="wms-3", container_no="MSKU5555555")   # the WMS corrects its record to the site's container
        self.assertEqual((out["updated"], out["errors"][0]["existing_cn_no"]), (0, site.cn_no))
        self.db.refresh(mine)
        self.assertEqual(mine.container_no, "TGHU1111111")

    def test_other_containers_directions_and_rejected_records_still_come_in(self):
        """对照：别的柜、同柜装柜方向、已驳回的记录不挡 WMS 推送。"""
        site = CT.create_container(self.body([self.emp.id]), self.admin, self.db)
        self.assertEqual(self.push(ext="a", container_no="TGHU2222222")["created"], 1)
        self.assertEqual(self.push(ext="b", load_type="load")["created"], 1)
        CT.reject_container(site.id, "录重了", self.admin, self.db)
        out = self.push(ext="c")
        self.assertEqual((out["created"], out["errors"]), (1, []))

    def test_the_remedy_for_a_split_record_with_booked_rows_names_the_pay_correction(self):
        """R3-M8：拆出的工时已经入账，「工时」里驳回不了（只能驳回待审批的）；提示改成没入账的驳回、已入账的请 HR 走工资更正。"""
        site, (row,) = self.site_record_split_and_booked()
        from backend.routers import timesheets as TS
        with self.assertRaises(HTTPException) as cm:   # why the old remedy could not be followed
            TS.reject_timesheet(row.id, TS.TimesheetRejectIn(reason="录重了"), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 400)
        with self.assertRaises(HTTPException) as cm:
            CT.create_container(self.body([self.emp.id]), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        detail = cm.exception.detail
        self.assertNotIn("拆出的工时到「工时」里驳回", detail)
        self.assertIn("还没入账的，在「工时」里驳回", detail)
        self.assertIn("已经入账的请 HR 走工资更正（不能直接删）", detail)


# ── R3-M9：日期只写在系统发出的那一份 ──────────────────────────────────────────────────────────────────────────────
@R3._own_tests_only
class DeadlineDateOnlyOnTheMailedCopyTests(R3.SlaDocumentTextTests):
    def downloads(self):
        args = dict(year=2026, month=10, warehouse_code="W1", client="Amazon", user=self.admin, db=self.db)
        md = SLA.report_markdown(**args).body.decode("utf-8")
        pdf = G08._pdf_text(SLA.report_pdf(inline=False, **args).body).replace("\n", " ")
        return md, pdf, SLA.report(**args)

    def mailed(self):
        from backend.services import mail_service as MS
        with mock.patch.object(MS, "smtp_send"):
            out = SLA.send_report(SLA.SendReportIn(year=2026, month=10, warehouse_code="W1", client="Amazon"), self.admin, self.db)
        self.assertEqual(out["status"], "sent")
        body = self.db.get(OutboundMail, out["id"]).body
        pdf = G08._pdf_text(self.db.get(FileBlob, out["file_id"]).data).replace("\n", " ")
        proofs = [self.db.get(DeliveryProof, i) for i in out["delivery_proofs"]]
        return body, pdf, proofs

    def test_werk_downloads_state_the_werktage_from_receipt_and_only_the_mail_the_date(self):
        md, pdf, page = self.downloads()
        for text in (md, pdf, page["markdown"]):
            self.assertIn("Abnahme verlangt", text)
            self.assertIn("Werktagen", text)
            self.assertNotIn("Frist bis", text)
        for text in (md, page["markdown"]):
            self.assertIn("innerhalb von 5 Werktagen (Montag bis Samstag, ohne gesetzliche Feiertage am Standort) nach Zugang", text)
            self.assertNotIn("07.11.2026", text)
            self.assertIn("要求验收（Abnahme verlangt）：甲方收到后 5", text)
        self.assertIn("Frist bis 07.11.2026", page["deadline_text_zh"])   # the internal page: as if sent today
        body, mailed_pdf, proofs = self.mailed()
        self.assertIn("Abnahme verlangt — Frist bis 07.11.2026", body)
        self.assertIn("Frist bis", mailed_pdf)
        self.assertIn("07.11.2026", mailed_pdf)
        # the date the mailed copy prints is the deadline of the proof recorded for it
        self.assertEqual([(p.sent_on, str(proof_dict(self.db, p, SENT)["deadline_until"])) for p in proofs],
                         [(SENT, "2026-11-07")])
        # a later download is still undated
        self.assertNotIn("Frist bis", self.downloads()[0])

    def test_dienst_downloads_name_the_objection_period_without_a_date(self):
        R3._as_dienst(self)
        md, pdf, page = self.downloads()
        for text in (md, pdf):
            self.assertIn("Einwandfrist", text)
            self.assertNotIn("Einwandfrist bis", text)
            self.assertNotIn("Abnahme verlangt", text)
        self.assertIn("服务证明的异议期为收到后 5", md)
        self.assertNotIn("异议期到", md)
        self.assertIn("异议期到 07.11.2026", page["deadline_text_zh"])
        body, mailed_pdf, _ = self.mailed()
        self.assertIn("Einwandfrist bis 07.11.2026", body)
        self.assertIn("Einwandfrist bis", mailed_pdf)

    def test_the_help_text_says_downloads_carry_no_date(self):
        sla = (M.FRONTEND / "pages" / "SlaReports.jsx").read_text(encoding="utf-8")
        self.assertIn("下载的 PDF / Markdown 不知道哪天发出，不写日期，只写「innerhalb von N Werktagen … nach Zugang」", sla)
        self.assertIn("<ProcessGuide", sla)


# ── R3-M6 / R3-P10：计费线的文件里没有模型或厂商的名字 ──────────────────────────────────────────────────────────────
# the names are stored rot13-encoded so that this file does not contain them either
_NAMES = [codecs.decode(n, "rot13") for n in ("pungtcg", "tcg-", "pynhqr", "nageuebcvp", "bcranv", "trzvav", "pbqrk", "pbcvybg")]
_LANE_FILES = ("backend/tests/test_p0r3_billing_lane.py", "backend/tests/test_p0r4_billing_lane.py",
               "backend/routers/finance.py", "backend/routers/external.py", "backend/routers/containers.py",
               "backend/routers/sla.py", "backend/services/sla_report.py", "backend/services/delivery_proofs.py",
               "frontend/src/pages/SlaReports.jsx")


class NoModelNamesTests(unittest.TestCase):
    def test_the_billing_lane_files_name_no_model_or_vendor(self):
        pattern = re.compile("|".join(re.escape(n) for n in _NAMES), re.IGNORECASE)
        for path in _LANE_FILES:
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(pattern.findall(text), [], path)
        self.assertIn("issue #128（外部复核者）", (ROOT / _LANE_FILES[0]).read_text(encoding="utf-8"))
