import unittest
from types import SimpleNamespace

from fastapi import HTTPException

from backend.routers.finance import _finance_doc_lines, _invoice_tax_missing


class FinanceValidationTests(unittest.TestCase):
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
