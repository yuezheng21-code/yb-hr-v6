"""Shared test setup of the WMS suite.

0.10 (docs/实施总计划_打卡人员与WMS.md, K14): seller billing, the client (seller) role, carrier labels, shop platforms,
seller webhooks, demo data and the stock leg of /api/v1/scans only run where own stock is on — mode 'stock' AND the
deployment switch WMS_ALLOW_STOCK=1. Most existing tests exercise exactly that behaviour on never-paired, empty-mode
warehouses (which count as 'stock' only with the switch), so the switch is on for the whole suite. The tests of the off
state (test_own_stock_off.py) turn it off with monkeypatch, and hub / labour warehouses are off whatever the switch."""
import os

os.environ["WMS_ALLOW_STOCK"] = "1"
