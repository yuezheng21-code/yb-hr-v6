"""阶段 0 第三轮（计费线）：议题 4 承揽 / 服务的开票门槛分开、SLA 邮件正文不露工时（issue #128）、F-M3、F-M5、F-M6、F-P2（集团一半）。

一条规则或发现一个测试，每个测试在 ebcb54c 上失败、改完通过：
· 议题 4：服务合同的服务证明登记为已发出当天就能开票，不等期限；甲方异议照样登记，不挡开票，草稿里列出提示（走更正 / 贷记单）。
  承揽不变：交付证明 + 合同的 N 个 Werktage 无异议，异议挡开票。
· 议题 4：承揽的月报（PDF、Markdown、邮件正文）写「Abnahme verlangt」，期限按合同的 deemed_acceptance_werktage 算；服务的月报写
  异议期。第四轮 R3-M9：日期（「Frist bis …」）只写在系统发出的那一份（当天登记交付证明），下载的只写「innerhalb von N Werktagen … nach
  Zugang」。
· issue #128（外部复核者）：承揽 / 服务按小时的最低承诺量，邮件正文不再露出实际工时；补差只写金额 / 另行结算，补差账单只开一笔总额。
· F-M3：删掉派遣行、同一次保存里改了兜底工时行的文字，兜底行不会因为位置继承派遣行的工作包；顺序调换时工作包行保留 Leistungsnachweis。
· F-M5：没拆分的柜记录可以改组员、人数和组薪（照样查权限范围），409 的提示指向这个入口。
· F-M6：没有派遣许可的公司开的发票，没有工作包的行写了派遣字样（Überlassung / Arbeitnehmerüberlassung / AÜG / Personalgestellung）→ 409。
· F-P2（集团一半）：在「集团 › 公司」缩短 Rental 579 的派遣许可或去掉派遣角色，会让进行中的派遣驻场违规时 → 409 placement_conflict。
日期固定，不依赖今天。"""
import json
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.container import ContainerRecord
from backend.models.finance import Invoice
from backend.models.group import LegalEntity
from backend.models.mail import OutboundMail
from backend.models.domain import WorkAssignment
from backend.routers import containers as CT
from backend.routers import finance as F
from backend.routers import sla as SLA
from backend.schemas.container import ContainerCreate
from backend.services import sla_report as S
from backend.services.delivery_proofs import proof_dict
from backend.tests import test_billing_gate_per_model as G08
from backend.tests import test_p0_14_money_small as M
from backend.tests.test_p0_staffing_rules import StaffingRulesFixture

OCT_1, OCT_31 = date(2026, 10, 1), date(2026, 10, 31)
SENT = date(2026, 11, 2)   # Monday; 5 Werktage = Tue 3 … Sat 7 (no holiday in any state) → Frist bis 07.11.2026


def _own_tests_only(cls):
    """Reuse another module's fixture class without running its tests again here (they stay in their own module)."""
    for name in dir(cls):
        if name.startswith("test") and name not in cls.__dict__:
            setattr(cls, name, None)
    return cls


def _as_dienst(case):
    """Turn the fixture's Amazon Werkvertrag (contract + package AMZ-W) into a Dienstvertrag."""
    case.werk_contract.delivery_model = "dienstvertrag"
    case.werk.delivery_model = "dienstvertrag"
    case.db.commit()


# ── 议题 4：开票门槛按合同类型分开 ──────────────────────────────────────────────────────────────────────────────
@_own_tests_only
class DienstBillsOnSentProofTests(G08.BillingGateTests):
    def setUp(self):
        super().setUp()
        _as_dienst(self)

    def test_a_dienst_proof_bills_the_day_it_is_sent_without_waiting(self):
        """服务：服务证明发出当天就能开票（承揽要等 5 个 Werktage）。"""
        proof = self.record_proof(sent_on=SENT)
        lines, warnings = self.draft(SENT)
        by_source = {l["source"]: l for l in lines}
        self.assertEqual(set(by_source), {"containers", "operations"}, warnings)
        self.assertEqual(by_source["operations"]["qty"], 300.0)
        for line in lines:
            self.assertEqual([(a["proof_id"], a["state"]) for a in line["acceptance"]], [(proof["id"], "sent")])
            self.assertEqual(line["delivery_model"], "dienstvertrag")
        listed = proof_dict(self.db, self.db.get(G08.DeliveryProof, proof["id"]), SENT)
        self.assertEqual((listed["state"], listed["billable"], listed["deadline_kind"], str(listed["deadline_until"])),
                         ("sent", True, "objection", "2026-11-07"))
        # a proof sent later than the draft's date is not sent yet on that date
        lines, warnings = self.draft(date(2026, 11, 1))
        self.assertEqual(lines, [])
        self.assertTrue(any("服务证明发出那天起再生成草稿" in w for w in warnings), warnings)

    def test_a_dienst_objection_is_recorded_but_does_not_block_and_is_listed(self):
        """服务：甲方异议登记后不挡开票（走更正 / 贷记单），草稿的提示里列出来。"""
        proof = self.record_proof(sent_on=SENT)
        SLA.decide_delivery_proof(proof["id"], SLA.ProofDecisionIn(decision="object", on=date(2026, 11, 3), note="柜数不对"),
                                  self.fin, self.db)
        lines, warnings = self.draft(date(2026, 11, 20))
        self.assertEqual({l["source"] for l in lines}, {"containers", "operations"}, warnings)
        self.assertEqual({a["state"] for l in lines for a in l["acceptance"]}, {"objected"})
        hint = [w for w in warnings if f"#{proof['id']}" in w and "提了异议" in w]
        self.assertEqual(len(hint), 2, warnings)   # one per source (containers, operations)
        self.assertTrue(all("照常计入" in w and "贷记单" in w and "柜数不对" in w for w in hint), hint)

    def test_a_broader_newer_dienst_objection_does_not_block_the_package_proof(self):
        package_proof = SLA.record_delivery_proof(SLA.DeliveryProofIn(
            customer_contract_id=self.werk_contract.id, work_package_id=self.werk.id, period_from=OCT_1, period_to=OCT_31,
            kind="leistungsnachweis", sent_on=SENT), self.fin, self.db)
        broad = self.record_proof(sent_on=date(2026, 11, 3))
        SLA.decide_delivery_proof(broad["id"], SLA.ProofDecisionIn(decision="object", on=date(2026, 11, 3), note="Menge"),
                                  self.fin, self.db)
        lines, warnings = self.draft(date(2026, 11, 3))
        self.assertEqual({a["proof_id"] for l in lines for a in l["acceptance"]}, {package_proof["id"]}, warnings)


@_own_tests_only
class WerkKeepsTheDeemedAcceptanceTests(G08.BillingGateTests):
    def test_werk_still_waits_for_the_period_and_an_objection_still_blocks(self):
        """承揽不变：发出后等 N 个 Werktage；异议挡开票。（控制组：改动前后都通过）"""
        proof = self.record_proof(sent_on=SENT)
        self.assertEqual(self.draft(SENT)[0], [])
        self.assertEqual(proof_dict(self.db, self.db.get(G08.DeliveryProof, proof["id"]), SENT)["state"], "waiting")
        SLA.decide_delivery_proof(proof["id"], SLA.ProofDecisionIn(decision="object", on=date(2026, 11, 3), note="x"),
                                  self.fin, self.db)
        self.assertEqual(self.draft(date(2026, 11, 20))[0], [])


# ── 议题 4：交付证明上的期限句；issue #128：邮件正文不露工时 ──────────────────────────────────────────────────────────
@_own_tests_only
class SlaDocumentTextTests(G08.SlaReportTests):
    def setUp(self):
        super().setUp()
        self.today = [mock.patch(t, return_value=SENT).start() for t in
                      ("backend.services.access.business_date", "backend.routers.sla.business_date")]
        from backend.routers import mail as R
        R.create_account(R.AccountIn(name="运营邮箱", address="ops@yuanbo.example", owner_dept="ops", smtp_host="smtp.example.com",
                                     username="ops@yuanbo.example", password="s3cret", is_default=True), self.admin, self.db)

    def tearDown(self):
        mock.patch.stopall()
        super().tearDown()

    def send(self):
        from backend.services import mail_service as MS
        with mock.patch.object(MS, "smtp_send"):
            out = SLA.send_report(SLA.SendReportIn(year=2026, month=10, warehouse_code="W1", client="Amazon"), self.admin, self.db)
        self.assertEqual(out["status"], "sent")
        return self.db.get(OutboundMail, out["id"]).body

    def texts(self):
        r = S.build(self.db, 2026, 10, "W1", "Amazon")
        return r, S.to_markdown(r), G08._pdf_text(S.to_pdf(r)).replace("\n", " "), self.send()

    def test_werk_documents_demand_acceptance_with_the_deadline_from_the_contract(self):
        r, md, pdf, mail = self.texts()
        self.assertEqual(r["deadlines"], {"werkvertrag": {"werktage": 5, "until": "2026-11-07"}})
        # R3-M9: the mailed copy names the last day; a copy built for download (md, pdf) states the Werktage from receipt
        self.assertIn("Abnahme verlangt — Frist bis 07.11.2026", mail)
        self.assertIn("Abnahme verlangt", pdf)
        self.assertIn("Abnahme verlangt: ", md)
        self.assertIn("innerhalb von 5 Werktagen", md)
        self.assertNotIn("Frist bis", md)
        self.assertIn("Abnahme verlangt — Frist bis 07.11.2026", S.to_markdown({**r, "deadline_dated": True}))
        # the contract field decides the date: 7 Werktage → Tue 3 … Tue 10 (Sunday not counted)
        SLA.set_contract_werktage(self.werk_contract.id, SLA.ContractWerktageIn(deemed_acceptance_werktage=7), self.fin, self.db)
        r7 = S.build(self.db, 2026, 10, "W1", "Amazon")
        self.assertIn("innerhalb von 7 Werktagen", S.to_markdown(r7))
        self.assertIn("Abnahme verlangt — Frist bis 10.11.2026", S.to_markdown({**r7, "deadline_dated": True}))

    def test_dienst_documents_name_the_objection_period_instead(self):
        _as_dienst(self)
        r, md, pdf, mail = self.texts()
        self.assertEqual(r["deadlines"], {"dienstvertrag": {"werktage": 5, "until": "2026-11-07"}})
        for text in (md, mail, pdf):
            self.assertNotIn("Abnahme verlangt", text)
        for text in (md, mail):
            self.assertIn("Gutschrift", text)
        # R3-M9: the date only in the mailed copy
        self.assertIn("Einwandfrist bis 07.11.2026", mail)
        self.assertIn("Einwandfrist: ", md)
        self.assertNotIn("Einwandfrist bis", md)
        self.assertIn("异议期到 07.11.2026", S.to_markdown({**r, "deadline_dated": True}))

    def test_the_mail_text_of_an_hours_based_commitment_shows_no_hours_only_the_amount(self):
        """issue #128：承揽按小时的最低承诺量，邮件正文（以前用内部 verdict）露出了实际工时 1,5 h。"""
        self.werk.min_monthly_volume, self.werk.min_volume_unit = 160, "h"
        self.rate(self.werk, "hour", 40.0, unit="h")
        self.db.commit()
        r = S.build(self.db, 2026, 10, "W1", "Amazon")
        self.assertEqual((r["kpis"]["volume_actual"], r["shortfall"]["state"], r["shortfall"]["amount"]), (1.5, "short", 6340.0))
        mail = self.send()
        md, pdf = S.to_markdown(r), G08._pdf_text(S.to_pdf(r))
        for text in (mail, md, pdf):
            for leak in ("1,5", "158,5", "作业工时", "Stunden"):
                self.assertNotIn(leak, text)
        self.assertIn("Ausgleichsbetrag 6.340,00 €", mail)
        self.assertIn("Ausgleichsbetrag 6.340,00 €", pdf.replace("\n", " "))
        self.assertIn("补差金额 6.340,00 €", md)
        # the shortfall invoice is one lump sum: no hours on the client's invoice either
        out = SLA.shortfall_invoice(SLA.ShortfallInvoiceIn(year=2026, month=10, warehouse_code="W1", client="Amazon"),
                                    self.fin, self.db)
        line = out["lines"][0]
        self.assertEqual((line["qty"], line["unit"], line["unit_price"], out["net"]), (1, "pauschal", 6340.0, 6340.0))
        self.assertNotIn("1,5", line["description"] + (self.db.get(Invoice, out["id"]).notes or ""))
        self.assertTrue(line["description"].startswith("Mindermengenausgleich 2026-10 ("))

    def test_an_aueg_report_keeps_its_hours_and_general_sentence(self):
        r = S.build(self.db, 2026, 10, "W1", "Temu")
        self.assertEqual(r["deadlines"], {})
        self.assertIn("Anwesenheit", G08._pdf_text(S.to_pdf(r)))
        self.assertNotIn("Abnahme verlangt", S.to_markdown(r))


# ── F-M3：编辑器按位置兜底不再把工作包给原来没有工作包的行 ──────────────────────────────────────────────────────────
@_own_tests_only
class InvoiceLineMatchTests(M.InvoiceCompanyTests):
    def fallback_draft(self, first_package):
        """L0: a package line with a Leistungsnachweis detail; L1: the builder's fallback hours line (warehouse rate)."""
        lines = [{"description": f"Leistung {first_package.package_no}", "qty": 10, "unit": "Std.", "unit_price": 30.0,
                  "source": "hours", "work_package_id": first_package.id, "package_no": first_package.package_no,
                  "delivery_model": first_package.delivery_model, "price_source": "work_package_rate",
                  "detail": [{"ref": "TS1", "date": "2026-09-03", "minutes": 600.0, "billed_minutes": 600.0}]},
                 {"description": "Dienstleistungen – Lager Essen (4 Einsätze)", "qty": 32, "unit": "Std.", "unit_price": 25.0,
                  "source": "hours", "warehouse": "W1", "price_source": "warehouse_rate"}]
        inv = Invoice(entity_id=self.yb.id, customer_id=self.customer.id, customer_name=self.customer.name,
                      customer_address=self.customer.address, period_from=M.START, period_to=M.END, lines=json.dumps(lines),
                      net=1100.0, vat=0, gross=1100.0, status="draft")
        self.db.add(inv)
        self.db.commit()
        return inv

    def lines(self, inv):
        return json.loads(self.db.get(Invoice, inv.id).lines)

    def issue(self, inv):
        with mock.patch.object(F, "invoice_pdf", return_value=b"%PDF"), mock.patch.object(F, "store_bytes") as sb:
            sb.return_value.id = 1
            return F.issue_invoice(inv.id, date(2026, 10, 2), self.fin, self.db)

    def test_deleting_the_aueg_line_and_rewording_the_fallback_line_issues(self):
        """F-M3（M1e）：按 409 的提示删掉 Rental 579 的行，同一次保存改了兜底行的文字 → 兜底行不带工作包，Yuan Bo 能开。"""
        self.complete_companies()
        aueg = self.package("aueg", entity=self.r579, no="R579-AUEG")
        inv = self.fallback_draft(aueg)
        with self.assertRaises(HTTPException):
            self.issue(inv)
        self.db.rollback()
        l = self.lines(inv)
        F.update_invoice(inv.id, F.InvoiceUpdate(lines=[{**l[1], "description": "Lagerdienstleistungen September"}]),
                         self.fin, self.db)
        after = self.lines(inv)
        self.assertEqual([(x["description"], x.get("work_package_id"), x.get("package_no")) for x in after],
                         [("Lagerdienstleistungen September", None, None)])
        self.assertEqual(self.issue(inv)["status"], "issued")

    def test_reordering_keeps_the_package_lines_detail_and_leaves_the_fallback_line_without_a_package(self):
        """F-M3（M1f）：没有工作包的行挪到前面，不会占掉工作包行的位置。"""
        self.complete_companies()
        werk = self.package("werkvertrag", entity=self.yb, no="YB-WERK")
        inv = self.fallback_draft(werk)
        l = self.lines(inv)
        F.update_invoice(inv.id, F.InvoiceUpdate(lines=[{**l[1], "description": "Lagerdienstleistungen September"},
                                                       {**l[0], "description": "Werkleistung neu"}]), self.fin, self.db)
        first, second = self.lines(inv)
        self.assertIsNone(first.get("work_package_id"))
        self.assertEqual((second["work_package_id"], second["price_source"], second["detail"][0]["ref"]),
                         (werk.id, "work_package_rate", "TS1"))

    def test_a_reworded_package_line_without_keys_still_keeps_its_package(self):
        """B2-M1 不倒退：客户端没有送回 keys 的改字行，位置和价格来源对得上时仍然是原来的工作包行。"""
        self.complete_companies()
        aueg = self.package("aueg", entity=self.r579, no="R579-AUEG")
        inv = self.fallback_draft(aueg)
        l = self.lines(inv)
        bare = {k: l[0][k] for k in ("qty", "unit", "unit_price", "source")}
        F.update_invoice(inv.id, F.InvoiceUpdate(lines=[{**bare, "description": "AÜ September"}, l[1]]), self.fin, self.db)
        self.assertEqual(self.lines(inv)[0].get("work_package_id"), aueg.id)


# ── F-M6：没有派遣许可的公司开票，没挂工作包的行写了派遣字样 → 409 ──────────────────────────────────────────────────
@_own_tests_only
class AuegWordingTests(M.InvoiceCompanyTests):
    def test_a_retyped_leasing_line_on_a_yuan_bo_invoice_is_refused(self):
        """M1d：删掉 Rental 579 的派遣行，手工录一行「Arbeitnehmerüberlassung …」，数量不同 → 以前照样开出。"""
        self.complete_companies()
        aueg = self.package("aueg", entity=self.r579, no="R579-AUEG")
        inv = self.draft(self.yb, [aueg])
        for text in ("Arbeitnehmerüberlassung Lager W1 Oktober", "Personalgestellung Oktober", "Leistung gem. AÜG",
                     "Überlassung von Lagerpersonal"):
            F.update_invoice(inv.id, F.InvoiceUpdate(lines=[{"description": text, "qty": 10.25, "unit": "Std.",
                                                             "unit_price": 30.0, "source": "manual"}]), self.fin, self.db)
            self.assertIsNone(json.loads(self.db.get(Invoice, inv.id).lines)[0].get("work_package_id"))
            with self.assertRaises(HTTPException) as cm:
                F.issue_invoice(inv.id, date(2026, 10, 2), self.fin, self.db)
            self.assertEqual(cm.exception.status_code, 409, text)
            self.assertIn("没有派遣许可", cm.exception.detail)
            self.db.rollback()
        self.assertEqual(self.db.get(Invoice, inv.id).status, "draft")

    def test_the_same_wording_is_fine_for_rental_579_and_other_wording_for_yuan_bo(self):
        self.complete_companies()
        line = {"description": "Arbeitnehmerüberlassung Lager W1 Oktober", "qty": 10, "unit": "Std.", "unit_price": 30.0,
                "source": "manual"}
        r_inv = Invoice(entity_id=self.r579.id, customer_id=self.customer.id)   # the check reads the company and the customer
        self.assertEqual(F._line_contract_problems(self.db, r_inv, [line]), [])
        y_inv = Invoice(entity_id=self.yb.id, customer_id=self.customer.id)
        self.assertEqual(len(F._line_contract_problems(self.db, y_inv, [line])), 1)
        ok = [{**line, "description": "Werkleistung Lager W1 Oktober"}, {**line, "description": "Auftrag 4711 Ausgleich"}]
        self.assertEqual(F._line_contract_problems(self.db, y_inv, ok), [])


# ── F-M5：没拆分的柜记录可以改组员 / 组薪 ────────────────────────────────────────────────────────────────────────
class ContainerCrewEditTests(M.Base014):
    def body(self, workers):
        return ContainerCreate(container_no="MSKU5555555", work_date=date(2026, 9, 3), warehouse_code="W1",
                               worker_ids=json.dumps(workers), group_size=max(len(workers), 1), group_pay=90.0,
                               start_time="08:00", load_type="unload")

    def test_the_crew_of_a_pending_external_record_is_set_on_that_record_and_it_is_approved(self):
        """M7-ext：WMS 推来的待完成柜记录没认出组员（worker_ids []），挡住了现场自己建的那条；现在在原记录上补组员再审批。"""
        ext = ContainerRecord(cn_no="CN-EXT", container_no="MSKU5555555", work_date=date(2026, 9, 3), warehouse_code="W1",
                              approval_status="pending", group_size=2, group_pay=90.0, worker_ids="[]", start_time="08:00",
                              source_system="wms", external_ref="x1")
        self.db.add(ext)
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            CT.create_container(self.body([self.emp.id, self.emp2.id]), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("改人员 / 组薪", cm.exception.detail)
        self.assertNotIn("请在原记录上改；", cm.exception.detail)
        CT.update_container(ext.id, CT.ContainerEdit(worker_ids=json.dumps([self.emp.id, self.emp2.id]), group_pay=95.0),
                            self.admin, self.db)
        self.db.refresh(ext)
        self.assertEqual((json.loads(ext.worker_ids), ext.group_size, ext.group_pay), ([self.emp.id, self.emp2.id], 2, 95.0))
        out = CT.approve_container(ext.id, CT.ContainerApproveIn(end_time="12:00"), self.admin, self.db)
        self.assertEqual(out.approval_status, "wh_approved")
        self.assertEqual(CT.split_to_timesheets(ext.id, self.admin, self.db)["created_timesheets"], 2)

    def test_crew_edits_are_validated_and_a_split_record_is_refused(self):
        cn = CT.create_container(self.body([self.emp.id]), self.admin, self.db)
        with self.assertRaises(HTTPException) as cm:
            CT.update_container(cn.id, CT.ContainerEdit(worker_ids="[1, 1]"), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 422)
        with self.assertRaises(HTTPException) as cm:
            CT.update_container(cn.id, CT.ContainerEdit(worker_ids='["x"]'), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 422)
        with self.assertRaises(HTTPException) as cm:   # the existing check: a worker the account may not see
            CT.update_container(cn.id, CT.ContainerEdit(worker_ids=json.dumps([self.emp.id, 99999])), self.admin, self.db)
        self.assertIn(cm.exception.status_code, (403, 404))
        self.db.rollback()
        CT.approve_container(cn.id, CT.ContainerApproveIn(end_time="12:00"), self.admin, self.db)
        out = CT.update_container(cn.id, CT.ContainerEdit(worker_ids=json.dumps([self.emp.id, self.emp2.id])), self.admin, self.db)
        self.assertEqual((out.approval_status, out.group_size), ("pending", 2))   # an approved record goes back to pending
        CT.approve_container(cn.id, CT.ContainerApproveIn(end_time="12:00"), self.admin, self.db)
        CT.split_to_timesheets(cn.id, self.admin, self.db)
        with self.assertRaises(HTTPException) as cm:
            CT.update_container(cn.id, CT.ContainerEdit(worker_ids=json.dumps([self.emp.id])), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 400)
        with self.assertRaises(HTTPException) as cm:   # a split record: the remedy is to reject and re-enter
            CT.create_container(self.body([self.emp.id]), self.admin, self.db)
        self.assertIn("驳回", cm.exception.detail)

    def test_the_pages_have_the_entry_and_keep_their_flow_blocks(self):
        containers = (M.FRONTEND / "pages" / "Containers.jsx").read_text(encoding="utf-8")
        self.assertIn("改人员 / 组薪", containers)
        self.assertIn("worker_ids: JSON.stringify(crewForm.worker_ids)", containers)
        sla = (M.FRONTEND / "pages" / "SlaReports.jsx").read_text(encoding="utf-8")
        self.assertIn("sent: ['已发出 · 可开票'", sla)
        self.assertIn("deadline_kind === 'objection'", sla)
        for page in (containers, sla):
            self.assertIn("<ProcessGuide", page)


# ── F-P2（集团一半）：集团公司改许可 / 角色要过 may_work 前后对比 ─────────────────────────────────────────────────────
class EntityChangeKeepsPlacementsTests(StaffingRulesFixture):
    def entity_body(self, e, **kw):
        from backend.routers import group as GR
        data = dict(code=e.code, name=e.name, short_name=e.short_name, roles=["aueg", "rental"], aueg_permit_no="AÜG-1",
                    aueg_permit_unlimited=True, aueg_permit_until=None)
        data.update(kw)
        return GR.EntityIn(**data)

    def test_shortening_the_permit_under_an_open_aueg_placement_is_refused(self):
        """RS-S6：许可缩短到 30.11.，进行中的派遣驻场 09.11. 起不设结束日 → 以前 200 OK。"""
        from backend.routers import group as GR
        placed = self.place(self.r_worker, "P-AUEG-W1", date(2026, 11, 9), None)
        with self.assertRaises(HTTPException) as cm:
            GR.update_entity(self.r579.id, self.entity_body(self.r579, aueg_permit_unlimited=False,
                                                            aueg_permit_until=date(2026, 11, 30)), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.detail["code"], "placement_conflict")
        self.assertEqual(cm.exception.detail["assignment_ids"], [placed["id"]])
        self.assertIn("aueg_permit", {b["code"] for b in cm.exception.detail["blockers"]})
        self.db.rollback()
        e = self.db.get(LegalEntity, self.r579.id)
        self.assertEqual((e.aueg_permit_unlimited, e.aueg_permit_until), (True, None))
        # dropping the aueg role is refused the same way
        with self.assertRaises(HTTPException) as cm:
            GR.update_entity(self.r579.id, self.entity_body(self.r579, roles=["rental"], aueg_permit_no=None), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.db.rollback()

    def test_a_change_that_breaks_no_placement_is_saved(self):
        from backend.routers import group as GR
        placed = self.place(self.r_worker, "P-AUEG-W1", date(2026, 11, 9), date(2026, 11, 20))
        out = GR.update_entity(self.r579.id, self.entity_body(self.r579, aueg_permit_unlimited=False,
                                                              aueg_permit_until=date(2026, 11, 30)), self.admin, self.db)
        self.assertEqual(str(out["aueg_permit_until"])[:10], "2026-11-30")
        self.assertEqual(self.db.get(WorkAssignment, placed["id"]).status, "planned")
        # the address of a company without placements: no check at all
        GR.update_entity(self.yb.id, GR.EntityIn(code=self.yb.code, name=self.yb.name, roles=["werkvertrag"],
                                                 address="Neue Str. 2"), self.admin, self.db)
        self.assertEqual(self.db.get(LegalEntity, self.yb.id).address, "Neue Str. 2")


if __name__ == "__main__":
    unittest.main()
