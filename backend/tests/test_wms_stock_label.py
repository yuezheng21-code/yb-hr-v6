"""0.10 HR wording (docs/实施总计划_打卡人员与WMS.md §3.1, K14; WMS builder not_done): stock is shown as 「自营仓（暂不开放）」
everywhere HR names the WMS modes — the mode label and the validation messages of the warehouse schema and of 开通 WMS
(ProvisionIn). Only the text changes: the validators still accept 'stock' (the refusal of a new or changed stock mode
stays in routers/warehouses.py, 422 STOCK_NOT_OPEN) and still reject an unknown mode."""
import unittest

from pydantic import ValidationError

from backend.models.warehouse import WMS_MODE_LABELS, WMS_MODES
from backend.routers import wms_links
from backend.schemas.warehouse import WarehouseCreate, WarehouseUpdate

CLOSED = "自营仓（暂不开放）"


class StockLabelTests(unittest.TestCase):
    def test_mode_label_of_stock(self):
        self.assertEqual(WMS_MODE_LABELS["stock"], CLOSED)
        self.assertEqual(set(WMS_MODE_LABELS), set(WMS_MODES))
        self.assertNotIn("自营库存", "".join(WMS_MODE_LABELS.values()))

    def test_warehouse_schema_message_names_stock_as_closed_and_still_accepts_it(self):
        for schema, extra in ((WarehouseCreate, {"code": "W1", "name": "Essen"}), (WarehouseUpdate, {})):
            with self.assertRaises(ValidationError) as ctx:
                schema(wms_mode="bogus", **extra)
            message = str(ctx.exception)
            self.assertIn(CLOSED, message)
            self.assertNotIn("自营库存", message)
            self.assertEqual(schema(wms_mode="STOCK", **extra).wms_mode, "stock")  # behaviour unchanged

    def test_provision_message_names_stock_as_closed_and_still_accepts_it(self):
        with self.assertRaises(ValidationError) as ctx:
            wms_links.ProvisionIn(wms_mode="none")
        self.assertIn(CLOSED, str(ctx.exception))
        self.assertNotIn("自营库存", str(ctx.exception))
        self.assertEqual(wms_links.ProvisionIn(wms_mode="stock").wms_mode, "stock")
        self.assertIsNone(wms_links.ProvisionIn().wms_mode)


if __name__ == "__main__":
    unittest.main()
