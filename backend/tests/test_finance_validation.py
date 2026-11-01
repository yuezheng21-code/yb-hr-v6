import json
import unittest
from datetime import date
from types import SimpleNamespace

from fastapi import HTTPException

from backend.routers.finance import (
    _customer_refund_remaining,
    _finance_doc_lines,
    _invoice_payment_values,
    _invoice_tax_missing,
    _storno_invoice_values,
    _storno_lines,
    _sync_invoice_tax,
    _totals,
    _validate_customer_refund,
)
from backend.services.finance_exports import (
    datev_buchungsstapel, datev_cash_receipt_booking, datev_finance_mapping,
    validate_datev_finance_mappings,
)


class FinanceValidationTests(unittest.TestCase):
    def test_invoice_tax_fields_follow_selected_treatment_and_proforma_is_zero_vat(self):
        invoice = SimpleNamespace(document_type="proforma", tax_treatment="domestic_standard",
                                  vat_rate=0.19, reverse_charge=False)
        _sync_invoice_tax(invoice)
        self.assertEqual((invoice.tax_treatment, invoice.vat_rate, invoice.reverse_charge), ("no_vat", 0.0, False))
        invoice.document_type = "standard_invoice"
        invoice.tax_treatment = "no_vat"
        invoice.vat_rate = 0.19
        _sync_invoice_tax(invoice)
        self.assertEqual((invoice.tax_treatment, invoice.vat_rate, invoice.reverse_charge), ("no_vat", 0.0, False))

    def test_invoice_totals_reject_negative_quantities_and_invalid_numbers(self):
        invalid_lines = [
            {"description": "Storage", "qty": -1, "unit_price": 10},
            {"description": "Storage", "qty": 1, "unit_price": -10},
            {"description": "Storage", "qty": float("inf"), "unit_price": 10},
            {"description": "Storage", "qty": 1, "unit_price": float("nan")},
        ]
        for line in invalid_lines:
            invoice = SimpleNamespace(kind="invoice", vat_rate=0.19, reverse_charge=False)
            with self.subTest(line=line), self.assertRaises(HTTPException):
                _totals(invoice, [line])

    def test_storno_invoice_totals_keep_negative_line_and_vat_sign(self):
        invoice = SimpleNamespace(kind="storno", vat_rate=0.19, reverse_charge=False)
        _totals(invoice, [{"description": "Storage", "qty": -1, "unit_price": 100}])
        self.assertEqual((invoice.net, invoice.vat, invoice.gross), (-100.0, -19.0, -119.0))

    def test_line_amount_rounds_the_exact_product_half_up(self):
        # Regression: 10.7 × 28.35 = 303.345 exactly → 303.35 (the SLA report's shortfall amount), not 303.34 from the
        # float product 303.34499999999997; the same for 0.7 × 2.05 and 12.5 × 1.13
        for qty, price, amount in ((10.7, 28.35, 303.35), (0.7, 2.05, 1.44), (12.5, 1.13, 14.13)):
            with self.subTest(qty=qty, price=price):
                invoice = SimpleNamespace(kind="invoice", vat_rate=0.19, reverse_charge=False)
                _totals(invoice, [{"description": "Mindermengenausgleich", "qty": qty, "unit_price": price}])
                self.assertEqual((json.loads(invoice.lines)[0]["amount"], invoice.net), (amount, amount))
                storno = SimpleNamespace(kind="storno", vat_rate=0.19, reverse_charge=False)
                _totals(storno, [{"description": "Storno", "qty": -qty, "unit_price": price}])
                self.assertEqual(storno.net, -amount)   # symmetric: the storno is exactly −original
                lines, net, _tax, _gross = _finance_doc_lines([{"description": "Beleg", "qty": qty, "unit_price": price, "vat_rate": 0}])
                self.assertEqual((lines[0]["amount"], net), (amount, amount))
        invoice = SimpleNamespace(kind="invoice", vat_rate=0.19, reverse_charge=False)
        _totals(invoice, [{"description": "Mindermengenausgleich", "qty": 10.7, "unit_price": 28.35}])
        self.assertEqual(invoice.gross, 360.99)

    def test_storno_preserves_original_document_and_tax_context(self):
        original = SimpleNamespace(
            id=7, invoice_no="RE-2026-00007", issue_date=__import__("datetime").date(2026, 10, 1),
            customer_id=4, customer_name="Kunde GmbH", customer_address="Musterstraße 1",
            customer_vat_id="DE123456789", document_type="export_invoice", supply_type="goods",
            tax_treatment="export_zero", tax_explanation="Ausfuhrlieferung", delivery_country="CN",
            export_reference="MRN-123", purchase_order="PO-42",
            service_date=__import__("datetime").date(2026, 9, 30),
            period_from=__import__("datetime").date(2026, 9, 1),
            period_to=__import__("datetime").date(2026, 9, 30),
            vat_rate=0.0, reverse_charge=False,
        )
        values = _storno_invoice_values(original, "Doppelte Abrechnung", "Finance")
        self.assertEqual(values["document_type"], "export_invoice")
        self.assertEqual(values["supply_type"], "goods")
        self.assertEqual(values["tax_treatment"], "export_zero")
        self.assertEqual(values["delivery_country"], "CN")
        self.assertEqual(values["export_reference"], "MRN-123")
        self.assertIn("RE-2026-00007", values["notes"])
        self.assertIn("Doppelte Abrechnung", values["notes"])

    def test_storno_is_issued_by_the_company_of_the_original_invoice(self):
        original = SimpleNamespace(
            id=8, invoice_no="YB-RE-2026-00001", issue_date=date(2026, 10, 31), customer_id=4, customer_name="Kunde GmbH",
            customer_address="Musterstraße 1", customer_vat_id=None, entity_id=3, period_from=date(2026, 10, 1),
            period_to=date(2026, 10, 31), vat_rate=0.19, reverse_charge=False,
        )
        # its own number series and letterhead (§ 14 Abs. 4 UStG, § 31 Abs. 5 UStDV) and its company's Buchungsstapel
        self.assertEqual(_storno_invoice_values(original, "Doppelt", "Finance")["entity_id"], 3)
        original.entity_id = None
        self.assertIsNone(_storno_invoice_values(original, "Doppelt", "Finance")["entity_id"])

    def test_storno_lines_reverse_the_original_amount(self):
        lines = _storno_lines([{"description": "Warehouse service", "qty": 2, "unit_price": 19.5, "amount": 39.0}])
        self.assertEqual(lines[0]["qty"], -2)
        self.assertEqual(lines[0]["amount"], -39.0)
        self.assertEqual(lines[0]["unit_price"], 19.5)

    def test_partial_invoice_payments_accumulate_and_default_to_remaining_balance(self):
        invoice = SimpleNamespace(gross=119.0, paid_amount=0.0)
        paid, status = _invoice_payment_values(invoice, 30.0)
        self.assertEqual((paid, status), (30.0, "issued"))
        invoice.paid_amount = paid
        paid, status = _invoice_payment_values(invoice, None)
        self.assertEqual((paid, status), (119.0, "paid"))

    def test_invoice_payment_rejects_overpayment_and_zero(self):
        invoice = SimpleNamespace(gross=119.0, paid_amount=30.0)
        for amount in (90.0, 0.0, -1.0, float("inf"), 1e308):
            with self.subTest(amount=amount), self.assertRaises(HTTPException) as raised:
                _invoice_payment_values(invoice, amount)
            self.assertEqual(raised.exception.status_code, 400)

    def test_customer_refund_balance_counts_only_prior_recorded_refunds(self):
        invoice = SimpleNamespace(kind="invoice", document_type="service_invoice", status="cancelled", paid_amount=90)
        self.assertEqual(_customer_refund_remaining(invoice, 35), 55)
        self.assertEqual(_validate_customer_refund(invoice, 35, 55), 55)

    def test_customer_refund_rejects_uncancelled_or_over_refunded_invoices(self):
        invoice = SimpleNamespace(kind="invoice", document_type="service_invoice", status="cancelled", paid_amount=90)
        with self.assertRaises(HTTPException) as raised:
            _validate_customer_refund(invoice, 35, 55.01)
        self.assertEqual(raised.exception.status_code, 400)
        with self.assertRaises(HTTPException) as raised:
            _validate_customer_refund(invoice, 35, 1e308)
        self.assertEqual(raised.exception.status_code, 400)
        invoice.status = "paid"
        with self.assertRaises(HTTPException) as raised:
            _customer_refund_remaining(invoice, 0)
        self.assertEqual(raised.exception.status_code, 400)

    def test_datev_finance_mapping_requires_explicit_numeric_account_and_normalizes_bu(self):
        clean = validate_datev_finance_mappings([{
            "doc_type": "expense_voucher", "direction": "payable", "tax_treatment": "standard",
            "vat_rate": 19, "category": "", "payment_method": "", "account": "4930", "bu": "9",
        }])
        self.assertEqual(clean[0]["bu"], "0009")
        self.assertEqual(datev_finance_mapping(clean, "expense_voucher", "payable", "standard", 19, "Travel"), clean[0])
        with self.assertRaises(ValueError):
            validate_datev_finance_mappings([{
                "doc_type": "expense_voucher", "direction": "payable", "tax_treatment": "standard",
                "vat_rate": 19, "account": "", "bu": "9",
            }])

    def test_datev_finance_mapping_prefers_category_specific_rule(self):
        mappings = validate_datev_finance_mappings([
            {"doc_type": "expense_voucher", "direction": "payable", "tax_treatment": "standard", "vat_rate": 19,
             "category": "", "account": "4930", "bu": "0009"},
            {"doc_type": "expense_voucher", "direction": "payable", "tax_treatment": "standard", "vat_rate": 19,
             "category": "Travel", "account": "4660", "bu": "0009"},
        ])
        self.assertEqual(datev_finance_mapping(mappings, "expense_voucher", "payable", "standard", 19, "travel")["account"], "4660")

    def test_customer_refund_datev_mapping_requires_a_payment_method_and_no_vat_key(self):
        base = {"doc_type": "customer_refund", "direction": "payable", "tax_treatment": "no_vat",
                "vat_rate": 0, "category": "", "payment_method": "bank_transfer", "account": "1200", "bu": ""}
        self.assertEqual(validate_datev_finance_mappings([base])[0]["payment_method"], "bank_transfer")
        with self.assertRaises(ValueError):
            validate_datev_finance_mappings([{**base, "payment_method": ""}])
        with self.assertRaises(ValueError):
            validate_datev_finance_mappings([{**base, "bu": "9"}])

    def test_linked_cash_receipt_mapping_requires_payment_method_and_no_vat_key(self):
        base = {"doc_type": "cash_receipt", "direction": "receivable", "tax_treatment": "no_vat",
                "vat_rate": 0, "category": "", "payment_method": "cash", "account": "1000", "bu": ""}
        mappings = validate_datev_finance_mappings([base])
        self.assertEqual(datev_finance_mapping(mappings, "cash_receipt", "receivable", "no_vat", 0,
                                               payment_method="cash"), mappings[0])
        with self.assertRaises(ValueError):
            validate_datev_finance_mappings([{**base, "payment_method": ""}])
        with self.assertRaises(ValueError):
            validate_datev_finance_mappings([{**base, "vat_rate": 19}])
        with self.assertRaises(ValueError):
            validate_datev_finance_mappings([{**base, "bu": "9"}])

    def test_linked_cash_receipt_credits_debtor_and_debits_mapped_payment_account(self):
        booking = datev_cash_receipt_booking(
            59.50, 10001, 1200, date(2026, 10, 21), "CR-2026-00001", "RE-2026-00001", "Kunde GmbH",
        )
        self.assertEqual((booking["amount"], booking["konto"], booking["gegenkonto"], booking["bu"]),
                         (-59.5, "10001", "1200", ""))
        data = datev_buchungsstapel(
            {"datev_fiscal_year_start": 1, "datev_account_length": 4}, [booking],
            date(2026, 10, 1), date(2026, 10, 31),
        )
        row = data.decode("cp1252").splitlines()[2].split(";")
        self.assertEqual((row[0], row[1], row[6], row[7], row[8], row[9]),
                         ("59,50", '"H"', "10001", "1200", '""', "2110"))

    def test_datev_export_writes_four_digit_bu_key(self):
        data = datev_buchungsstapel(
            {"datev_fiscal_year_start": 1, "datev_revenue_account": "8400", "datev_berater_nr": "1", "datev_mandant_nr": "1"},
            [{"amount": -119, "konto": 70001, "gegenkonto": 4930, "bu": "9", "belegdatum": __import__("datetime").date(2026, 10, 1),
              "beleg1": "EX-2026-00001", "beleg2": "INV-1", "text": "Supplier"}],
            __import__("datetime").date(2026, 10, 1), __import__("datetime").date(2026, 10, 31),
        )
        row = data.decode("cp1252").splitlines()[2].split(";")
        self.assertEqual(row[8], '"0009"')

    def test_invoice_document_lines_round_net_tax_and_gross(self):
        lines, net, tax, gross = _finance_doc_lines([
            {"description": "Warehouse service", "qty": 2, "unit_price": 19.50, "vat_rate": 19},
        ])
        self.assertEqual((net, tax, gross), (39.00, 7.41, 46.41))
        self.assertEqual(lines[0]["amount"], 39.00)
        self.assertEqual(lines[0]["vat"], 7.41)

    def test_negative_finance_line_is_rejected(self):
        with self.assertRaises(HTTPException) as raised:
            _finance_doc_lines([
                {"description": "Invalid refund", "qty": -1, "unit_price": 5, "vat_rate": 19},
            ])
        self.assertEqual(raised.exception.status_code, 400)

    def test_non_finite_finance_line_values_are_rejected(self):
        for field, value in (("qty", float("inf")), ("unit_price", float("nan")), ("vat_rate", float("nan"))):
            with self.subTest(field=field), self.assertRaises(HTTPException):
                _finance_doc_lines([{"description": "Invalid value", "qty": 1, "unit_price": 5,
                                     "vat_rate": 19, field: value}])

    def test_reverse_charge_requires_customer_vat_id_and_explanation(self):
        invoice = SimpleNamespace(
            document_type="service_invoice",
            tax_treatment="reverse_charge",
            reverse_charge=True,
            tax_explanation="",
            delivery_country=None,
            export_reference=None,
        )
        customer = SimpleNamespace(country="DE", vat_id=None)
        missing = _invoice_tax_missing(invoice, customer)
        self.assertIn("客户 USt-IdNr.", missing)
        self.assertIn("§ 13b/反向征收说明", missing)

    def test_eu_zero_rate_requires_non_german_country_vat_and_reason(self):
        invoice = SimpleNamespace(
            document_type="export_invoice",
            supply_type="goods",
            tax_treatment="intra_community_zero",
            reverse_charge=False,
            tax_explanation="",
            delivery_country="DE",
            export_reference=None,
        )
        customer = SimpleNamespace(country="DE", vat_id=None)
        missing = _invoice_tax_missing(invoice, customer)
        self.assertIn("客户国家必须为德国以外的欧盟成员国", missing)
        self.assertIn("客户 USt-IdNr.", missing)
        self.assertIn("免税/反向征收依据说明", missing)

    def test_eu_zero_rate_rejects_a_non_eu_country_even_with_a_vat_id(self):
        invoice = SimpleNamespace(
            document_type="export_invoice",
            supply_type="goods",
            tax_treatment="intra_community_zero",
            reverse_charge=False,
            tax_explanation="Cross-border treatment reviewed",
            delivery_country="US",
            export_reference=None,
        )
        customer = SimpleNamespace(country="US", vat_id="US-123")
        self.assertIn("客户国家必须为德国以外的欧盟成员国", _invoice_tax_missing(invoice, customer))

    def test_export_zero_rate_rejects_an_eu_destination(self):
        invoice = SimpleNamespace(
            document_type="export_invoice",
            supply_type="goods",
            tax_treatment="export_zero",
            reverse_charge=False,
            tax_explanation="Evidence retained",
            delivery_country="FR",
            export_reference="REF-1",
        )
        customer = SimpleNamespace(country="DE", vat_id=None)
        self.assertIn("出口零税率的交付国家必须为欧盟以外国家（请核验特殊税区）", _invoice_tax_missing(invoice, customer))

    def test_cross_border_zero_rate_is_blocked_for_warehouse_services(self):
        invoice = SimpleNamespace(
            document_type="service_invoice",
            supply_type="service",
            tax_treatment="export_zero",
            reverse_charge=False,
            tax_explanation="Customer is outside the EU",
            delivery_country="US",
            export_reference="REF-1",
        )
        customer = SimpleNamespace(country="US", vat_id=None)
        self.assertIn(
            "欧盟/第三国零税率仅用于符合条件的货物交付；仓储、人力等服务应选择经财务核验的服务税务处理",
            _invoice_tax_missing(invoice, customer),
        )

    def test_export_zero_rate_accepts_complete_country_evidence_and_reason(self):
        invoice = SimpleNamespace(
            document_type="export_invoice",
            supply_type="goods",
            tax_treatment="export_zero",
            reverse_charge=False,
            tax_explanation="Export supply evidence retained",
            delivery_country="CN",
            export_reference="MRN-2026-001",
        )
        customer = SimpleNamespace(country="DE", vat_id=None)
        self.assertEqual(_invoice_tax_missing(invoice, customer), [])


if __name__ == "__main__":
    unittest.main()

