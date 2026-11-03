"""Phase 0 batch 1, WMS lane fix round (checker findings wms-1 … wms-6 of docs/实施总计划_打卡人员与WMS.md §3.1, 0.10):

  wms-1 「待面单」 parcels can be finished from the screens: 「补登面单」 on the PDA (打包复核 / 装车交接) and in the
        console (打包复核 / 出库交接) — scan the tracking number, optionally add the warehouse's label file, POST
        /api/v2/packages/{id}/label. package_view carries has_label; the console prints only a stored label (no 404
        toast after every hub pack); GET /api/v2/packages/awaiting-label lists the parcels waiting for their label.
  wms-2 WMS_SEED_DEMO_DATA_ON_BOOT=1 outside own stock: the boot seed says why it skips instead of stopping the start.
  wms-3 the seller shop channel is cut outside own stock: run_platform_tasks skips, the task retry is refused (409).
  wms-4 the mode switch report is read only for real: WMS_SKIP_BOOTSTRAP=1 before main is imported, a read-only session.
  wms-5 outside own stock an admin still voids the old seller fees (reason required) on a minimal list that shows only
        while there are any; the report lists the fee ids.
  wms-6 v1 shipments: a tracking number without a label is 'tracking_only' outside own stock, as in v2.

conftest.py turns WMS_ALLOW_STOCK on; hub warehouses are off whatever the switch. Page code runs under node
(tests/ui_harness.js)."""
import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from datetime import date

import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import test_own_stock_off as T  # helpers only (module attribute access: its tests are not collected again here)
import main
from ext import modeswitch, platforms
from ext.models import FeeEntry, Package, PlatformConnection, PlatformTask, WmsException

client = T.client
RUN = uuid.uuid4().hex[:6]
WMS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(WMS_DIR, "scripts", "mode_switch_report.py")
HARNESS = os.path.join(os.path.dirname(__file__), "ui_harness.js")
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node not installed")


def node(probe: str, data: dict) -> dict:
    """Run `probe` (an async function body: H = harness, D = data) under node; returns what it returns."""
    script = (f"const H = require({json.dumps(HARNESS)});\nconst D = JSON.parse(process.argv[1]);\n"
              f"(async () => {{\n{probe}\n}})().then(r => {{ console.log('@@' + JSON.stringify(r)); process.exit(0); }},"
              " e => { console.log('@@' + JSON.stringify({error: String(e && e.stack || e)})); process.exit(0); });")
    r = subprocess.run(["node", "-e", script, json.dumps(data)], capture_output=True, text=True, timeout=60)
    line = next((x for x in r.stdout.splitlines()[::-1] if x.startswith("@@")), None)
    assert line, (r.stdout, r.stderr)
    out = json.loads(line[2:])
    assert "error" not in out, out["error"]
    return out


def block(src: str, start: str) -> str:
    """The source from `start` to the brace that closes the first '{' after it (function / arrow body)."""
    i = src.index(start)
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
    raise AssertionError("unbalanced: " + start)


def static(name: str) -> str:
    with open(os.path.join(WMS_DIR, "static", name), encoding="utf-8") as fh:
        return fh.read()


def ready_to_pack(t: dict, ref: str) -> dict:
    """An order of one SKU-A, picked and pack-scanned (stock from T.run_flows)."""
    order = T.api(t, "POST", "/api/v2/orders", expect=201, json={
        "client_code": T.CL, "external_ref": ref, "carrier_channel": "DHL-DE", "ship_to_name": "Erika", "ship_to_street": "Weg 1",
        "ship_to_city": "Köln", "ship_to_zip": "50667", "ship_to_country": "DE", "lines": [{"sku": "SKU-A", "quantity": 1}]})
    T.api(t, "POST", f"/api/v2/orders/{order['id']}/release")
    wave = T.api(t, "POST", "/api/v1/oms/waves", json={"order_ids": [order["id"]]}, expect=201)
    alloc = wave["allocations"][0]
    T.api(t, "POST", f"/api/v2/waves/{wave['id']}/scan-pick", "worker", json={"event_id": T.ev(), "allocation_id": alloc["id"],
          "location_code": alloc["location"], "sku": "SKU-A", "quantity": 1})
    T.api(t, "POST", f"/api/v2/orders/{order['id']}/pack-scan", "worker", json={"event_id": T.ev(), "sku": "SKU-A", "quantity": 1})
    return order


# ── wms-1: has_label, the 待面单 list, 补登面单 ───────────────────────────────────────

def test_package_view_has_label_and_the_awaiting_label_list():
    t = T.make_tenant("p1hub", "hub")
    T.master_data(t, 0)
    T.run_flows(t)
    a = ready_to_pack(t, f"AL-A-{RUN}")
    packed = T.api(t, "POST", f"/api/v2/orders/{a['id']}/packages", "worker", expect=201, json={"weight_g": 500})
    pkg = packed["packages"][0]
    assert pkg["awaiting_label"] is True and pkg["has_label"] is False and pkg["tracking_no"] == ""
    rows = T.api(t, "GET", "/api/v2/packages/awaiting-label", "worker")
    assert [(r["id"], r["order_ref"], r["carrier"]) for r in rows] == [(pkg["id"], f"AL-A-{RUN}", "dhl")]
    assert all(not k.startswith("ship_to") for k in rows[0]) and "tracking_no" not in rows[0]  # no end customer, no internal key
    # a parcel with only a scanned tracking number: no label stored here, nothing to print
    b = ready_to_pack(t, f"AL-B-{RUN}")
    scanned = T.api(t, "POST", f"/api/v2/orders/{b['id']}/packages", "worker", expect=201,
                    json={"weight_g": 500, "tracking_no": f"JJDB{RUN}"})
    assert scanned["packages"][0]["has_label"] is False and scanned["packages"][0]["awaiting_label"] is False
    assert client.get(f"/api/v2/packages/{scanned['packages'][0]['id']}/label", headers=t["H"]["worker"]).status_code == 404
    # 补登面单 with the warehouse's ZPL: stored, printable, off the list
    zpl = "^XA^FO40,40^A0N,30,30^FDwarehouse label^FS^XZ"
    done = T.api(t, "POST", f"/api/v2/packages/{pkg['id']}/label", "worker",
                 json={"tracking_no": f"jjda{RUN}", "label_format": "zpl", "label_content": zpl})
    assert done["packages"][0]["has_label"] is True and done["packages"][0]["awaiting_label"] is False
    assert client.get(f"/api/v2/packages/{pkg['id']}/label", headers=t["H"]["worker"]).text == zpl
    assert T.api(t, "GET", "/api/v2/packages/awaiting-label", "worker") == []
    assert T.api(t, "GET", f"/api/v2/pack/order/AL-A-{RUN}", "worker")["packages"][0]["has_label"] is True
    # own stock (switch on, tests / demos): the generated label is stored → has_label
    s = T.make_tenant("p1stock", "stock")
    T.master_data(s, 100000)
    out = T.run_flows(s)
    assert T.api(s, "GET", f"/api/v2/orders/{out['order']['id']}")["packages"][0]["has_label"] is True


def test_awaiting_label_list_is_staff_only_and_per_warehouse():
    t = T.make_tenant("p1other", "hub")
    assert T.api(t, "GET", "/api/v2/packages/awaiting-label") == []  # another warehouse's 待面单 parcels are not here
    assert client.get("/api/v2/packages/awaiting-label", headers=t["H"]["client"]).status_code in (401, 403)


AWAITLABEL = """
const t = H.page({routes: D.routes});
t.ctx.btoa = s => Buffer.from(s, 'binary').toString('base64');
t.ctx.TextEncoder = TextEncoder;
t.load('v2.js'); t.load('awaitlabel.js');
const file = (name, type, data) => ({name, type, size: data.length, text: async () => data,
  arrayBuffer: async () => Uint8Array.from(Buffer.from(data, 'binary')).buffer});
await t.ctx.W.AL.submit('P1', '  jjd001 ', file('label.zpl', 'text/plain', '^XA^FDx^FS^XZ'));
await t.ctx.W.AL.submit('P2', 'JJD002', file('label.pdf', 'application/pdf', '%PDF-1.4 x'));
await t.ctx.W.AL.submit('P3', 'JJD003');
const errors = [];
for (const [trk, f] of [['ab', null], ['JJD004', file('label.docx', '', 'x')]]) {
  try { await t.ctx.W.AL.submit('P4', trk, f); } catch (e) { errors.push(e.message); }
}
return {calls: t.calls, errors, accept: t.ctx.W.AL.ACCEPT};
"""


@needs_node
def test_awaitlabel_posts_the_tracking_number_and_the_optional_label_file():
    routes = [{"method": "POST", "prefix": "/api/v2/packages/", "body": {"packages": []}}]
    out = node(AWAITLABEL, {"routes": routes})
    posts = [(c["method"], c["path"], c["body"]) for c in out["calls"]]
    assert posts == [
        ("POST", "/api/v2/packages/P1/label", {"tracking_no": "jjd001", "label_format": "zpl", "label_content": "^XA^FDx^FS^XZ"}),
        ("POST", "/api/v2/packages/P2/label", {"tracking_no": "JJD002", "label_format": "pdf",
                                               "label_content": "JVBERi0xLjQgeA=="}),
        ("POST", "/api/v2/packages/P3/label", {"tracking_no": "JJD003"})]
    assert len(out["errors"]) == 2 and "运单号" in out["errors"][0] and "PDF / PNG / GIF / ZPL" in out["errors"][1]
    assert ".pdf" in out["accept"] and ".zpl" in out["accept"]


CONSOLE_PREFIX = ("const {$, $$, esc, api, get, post, put, run, table, badge, form, money, dt, uid} = W;\n"
                  "const S = W.statusMap;\nconst views = {};\n")

CONSOLE_PACK = """
const t = H.page({routes: D.routes});
t.load('v2.js'); t.load('awaitlabel.js');
const mainEl = t.consoleGlobals();
mainEl.innerHTML = '<input id="pkOrder" value="ORD-1"><div id="pkBody"></div>';
const toasts = [];
t.run('W.me = ' + JSON.stringify(D.me) + ';');
t.ctx.W.toast = (m, ok) => toasts.push([String(m), ok !== false]);
t.run(D.code + 'globalThis.loadPack = loadPack;');
await t.ctx.loadPack(); await t.settle();
const html = t.$('#pkBody').innerHTML;
const res = {html, labels: t.acts.map(a => a.label)};
const before = t.calls.length;
if (D.click === 'pack') {
  await t.acts.filter(a => a.label === '生成包裹 / 打印面单').pop().fn(); await t.settle();
} else {
  await t.acts.filter(a => a.label === '补登面单').pop().fn(); await t.settle();
  t.$('#alTrk').value = 'jjd777';
  t.$('#alGo').click(); await t.settle();
}
res.after = t.calls.slice(before).map(c => [c.method, c.path, c.body === undefined ? null : c.body]);
res.toasts = toasts;
return res;
"""


def console_pack(order: dict, packed: dict, me: dict, click: str = "pack") -> dict:
    src = static("console.html")
    code = CONSOLE_PREFIX + "\n".join(block(src, start) for start in (
        "function attachLabelDlg(p, done)", "function awaitingHtml(rows, done)", "async function loadPack()")) + "\n"
    routes = [{"path": "/api/v2/pack/order/ORD-1", "body": order},
              {"method": "POST", "path": "/api/v2/orders/O1/packages", "body": packed},
              {"method": "POST", "path": "/api/v2/packages/P0/label", "body": order},
              {"path": "/api/v2/packages/P9/label", "body": {"ok": True}}]
    return node(CONSOLE_PACK, {"code": code, "routes": routes, "me": me, "click": click})


def pkg(pid: str, **over) -> dict:
    return {"id": pid, "package_no": f"ORD-1-{pid}", "status": "packed", "tracking_no": "", "weight_g": 500,
            "awaiting_label": False, "has_label": False, "label_status": "", **over}


def order(packages: list) -> dict:
    return {"id": "O1", "external_ref": "ORD-1", "status": "packing", "order_type": "b2c", "carrier_channel": "DHL-DE",
            "lines": [{"sku": "SKU-A", "quantity": 1, "packed_qty": 1}], "packages": packages, "tracking_no": ""}


@needs_node
def test_console_pack_prints_only_a_stored_label_and_says_awaiting_label():
    hub = {"role": "admin", "own_stock": False}
    awaiting = order([pkg("P1", status="awaiting_label", awaiting_label=True, label_status="待面单")])
    out = console_pack(order([]), awaiting, hub)
    assert [c[0] + " " + c[1] for c in out["after"]][:1] == ["POST /api/v2/orders/O1/packages"]
    assert not any(c[1].endswith("/label") for c in out["after"]), out["after"]  # no GET …/label → no 404 toast
    assert out["toasts"] and out["toasts"][0][1] is True and "待面单" in out["toasts"][0][0], out["toasts"]
    assert all(ok for _, ok in out["toasts"]), out["toasts"]
    assert "还没有面单就留空" in out["html"] and "实时面单渠道留空" not in out["html"]  # the stale field label is gone (hub)
    # only a tracking number scanned (no label stored): nothing to print either
    out = console_pack(order([]), order([pkg("P2", tracking_no="JJD2")]), hub)
    assert not any(c[1].endswith("/label") for c in out["after"]) and all(ok for _, ok in out["toasts"]), out
    # a stored label (own stock: live or generated label) is printed as before
    out = console_pack(order([]), order([pkg("P9", tracking_no="JJD9", has_label=True)]), {"role": "admin", "own_stock": True})
    assert ["GET", "/api/v2/packages/P9/label", None] in out["after"], out["after"]
    assert "实时面单渠道留空" in out["html"]


@needs_node
def test_console_pack_lists_the_orders_awaiting_parcels_with_attach_label():
    packed = order([pkg("P0", status="awaiting_label", awaiting_label=True, label_status="待面单")])
    out = console_pack(packed, packed, {"role": "worker", "own_stock": False}, click="attach")
    assert "本单待面单 1 个包裹" in out["html"] and "补登面单" in out["labels"]
    assert ["POST", "/api/v2/packages/P0/label", {"tracking_no": "jjd777"}] in out["after"], out["after"]
    assert any("已补登面单" in m for m, ok in out["toasts"] if ok), out["toasts"]


CONSOLE_VIEW = """
const t = H.page({routes: D.routes});
t.load('v2.js'); t.load('awaitlabel.js');
const mainEl = t.consoleGlobals();
const toasts = [];
t.run('W.me = ' + JSON.stringify(D.me) + ';');
t.ctx.W.toast = (m, ok) => toasts.push([String(m), ok !== false]);
t.ctx.LAUNCH = {renderSide() { t.ctx.sideRendered = (t.ctx.sideRendered || 0) + 1; }};
t.run(D.code + 'globalThis.views = views;');
await t.ctx.views[D.view](); await t.settle();
const res = {html: mainEl.innerHTML, labels: t.acts.map(a => a.label), me: t.ctx.W.me, sideRendered: t.ctx.sideRendered || 0, steps: []};
const before = t.calls.length;
const a = t.acts.filter(x => x.label === D.click).pop();
if (a) {
  await a.fn(); await t.settle();
  for (const reason of D.reasons || []) {
    if (t.$('#fvReason')) { t.$('#fvReason').value = reason; t.$('#fvGo').click(); await t.settle(); }
    else if (t.$('#alTrk')) { t.$('#alTrk').value = reason; t.$('#alGo').click(); await t.settle(); }
    res.steps.push(t.calls.slice(before).filter(c => c.method === 'POST').length);
  }
}
res.after = t.calls.slice(before).map(c => [c.method, c.path, c.body === undefined ? null : c.body]);
res.toasts = toasts;
return res;
"""


def console_view(view: str, starts: tuple, routes: list, me: dict, click: str, reasons=()) -> dict:
    src = static("console.html")
    code = CONSOLE_PREFIX + "\n".join(block(src, s) + (";" if "=>" in s else "") for s in starts) + "\n"
    return node(CONSOLE_VIEW, {"code": code, "routes": routes, "me": me, "view": view, "click": click, "reasons": list(reasons)})


AWAITING_ROW = {"id": "P5", "package_no": "ORD-5-1", "order_id": "O5", "order_ref": "ORD-5", "carrier": "dhl", "weight_g": 800,
                "box_label": "", "created_at": "2026-11-03T08:00:00+00:00"}


@needs_node
def test_console_manifest_view_has_attach_label_for_awaiting_parcels():
    routes = [{"path": "/api/v2/manifests", "body": []}, {"path": "/api/v2/packages/awaiting-label", "body": [AWAITING_ROW]},
              {"method": "POST", "path": "/api/v2/packages/P5/label", "body": order([])}]
    out = console_view("manifest", ("function attachLabelDlg(p, done)", "function awaitingHtml(rows, done)", "views.manifest = async () =>"),
                       routes, {"role": "worker", "own_stock": False}, "补登面单", reasons=["JJD555"])
    assert "待面单的包裹 1 个" in out["html"] and "ORD-5-1" in out["html"] and "补登面单" in out["html"]  # flow block step too
    assert "wguide" in out["html"]  # the page keeps its flow block
    assert ["POST", "/api/v2/packages/P5/label", {"tracking_no": "JJD555"}] in out["after"], out["after"]


@needs_node
def test_console_pack_view_lists_awaiting_parcels_and_keeps_the_flow_block():
    routes = [{"path": "/api/v2/packages/awaiting-label", "body": [AWAITING_ROW]},
              {"method": "POST", "path": "/api/v2/packages/P5/label", "body": order([])}]
    out = console_view("pack", ("function attachLabelDlg(p, done)", "function awaitingHtml(rows, done)", "async function loadPack()",
                                "views.pack = async () =>"),
                       routes, {"role": "worker", "own_stock": False}, "补登面单", reasons=["JJD556"])
    assert "wguide" in out["html"] and "待面单的包裹 1 个" in out["html"] and "面单还没到就留空" in out["html"]
    assert ["POST", "/api/v2/packages/P5/label", {"tracking_no": "JJD556"}] in out["after"], out["after"]


PDA_PREFIX = r"""
const {$, $$, esc, get, post, run, uid, beep, toast} = W;
const rootEl = document.createElement('div'); rootEl.id = 'root'; document.body.appendChild(rootEl);
function screen(title, html) { globalThis.lastTitle = title; rootEl.innerHTML = html; }
function onEnter(sel, fn) { const el = $(sel); if (el) el.onkeydown = e => { if (e.key === 'Enter') fn(el.value.trim(), el); }; }
function fail() { globalThis.failed = (globalThis.failed || 0) + 1; }
function packOrder(o) { globalThis.packOrderCalled = o.id; }
function loadScan(id) { globalThis.loadScanCalled = id; }
const tPill = (label, cls) => `<span class="badge ${esc(cls || '')}">${esc(label)}</span>`;
"""

PDA = """
const t = H.page({routes: D.routes, pathname: '/pda'});
t.load('v2.js'); t.load('awaitlabel.js');
const toasts = [];
t.ctx.W.toast = (m, ok) => toasts.push([String(m), ok !== false]);
t.run(D.code + 'globalThis.pack = pack; globalThis.load = load;');
await t.ctx[D.screen](); await t.settle();
const res = {html: t.$('#root').innerHTML + (t.$('#aw') ? t.$('#aw').innerHTML : ''), title: t.ctx.lastTitle};
const before = t.calls.length;
t.$('[data-al="P5"]').click(); await t.settle();
res.attachTitle = t.ctx.lastTitle; res.attachHtml = t.$('#root').innerHTML;
t.$('#atrk').value = 'jjd558';
t.$('#ago').click(); await t.settle();
res.after = t.calls.slice(before).map(c => [c.method, c.path, c.body === undefined ? null : c.body]);
res.backTitle = t.ctx.lastTitle;
res.toasts = toasts;
return res;
"""


@needs_node
@pytest.mark.parametrize("screen,title", [("pack", "打包复核"), ("load", "装车交接")])
def test_pda_pack_and_handover_screens_attach_the_label(screen, title):
    src = static("pda.html")
    withref = next(line for line in src.splitlines() if line.startswith("const withRef = "))
    code = PDA_PREFIX + "\n".join([block(src, "function awaitingItems(rows)"), block(src, "function bindAwaiting(rows, back)"),
                                   block(src, "function attachLabel(p, back)"), withref, block(src, "async function pack()"),
                                   block(src, "async function load()")]) + "\n"
    routes = [{"path": "/api/v2/manifests", "body": []}, {"path": "/api/v2/packages/awaiting-label", "body": [AWAITING_ROW]},
              {"method": "POST", "path": "/api/v2/packages/P5/label", "body": order([])}]
    out = node(PDA, {"code": code, "routes": routes, "screen": screen})
    assert out["title"] == title and "待面单 1 个包裹" in out["html"] and "ORD-5-1" in out["html"] and "订单 ORD-5" in out["html"]
    assert out["attachTitle"] == "补登面单" and 'id="atrk"' in out["attachHtml"] and 'type="file"' in out["attachHtml"]
    assert ["POST", "/api/v2/packages/P5/label", {"tracking_no": "jjd558"}] in out["after"], out["after"]
    assert out["backTitle"] == title and any("已补登面单" in m for m, ok in out["toasts"] if ok), out


def test_pages_load_awaitlabel_and_pda_prints_only_a_stored_label():
    for page in ("/console", "/pda"):
        assert '<script src="/static/awaitlabel.js"></script>' in client.get(page).text, page
    assert client.get("/static/awaitlabel.js").status_code == 200
    pda = static("pda.html")
    go = block(pda, "if ($('#go')) $('#go').onclick = async () =>")
    assert "p.has_label && !p.awaiting_label" in go and "补登面单" in go


# ── wms-2: boot seed outside own stock ──────────────────────────────────────────────────

def test_seed_on_boot_skips_with_a_reason_outside_own_stock(monkeypatch):
    t = T.make_tenant("p2seed", "hub")
    monkeypatch.setenv("WMS_SEED_DEMO_DATA_ON_BOOT", "1")
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", t["slug"])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        main.seed_qa_data_on_boot()  # used to raise HTTPException(409) at import → the WMS did not start
    assert "TEST WMS data not loaded: own stock is off" in buf.getvalue() and t["slug"] in buf.getvalue()
    with main.SessionLocal() as db:
        assert not db.scalar(select(main.User.id).where(main.User.tenant_id == t["id"], main.User.username.like("demo.%")))
    # a stock warehouse with the switch off says the same
    s = T.make_tenant("p2stock", "stock")
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", s["slug"])
    monkeypatch.setenv("WMS_ALLOW_STOCK", "0")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        main.seed_qa_data_on_boot()
    assert "own stock is off" in buf.getvalue()


# ── wms-3: no shop push outside own stock ──────────────────────────────────────────────

def _queued_push(t: dict, status: str) -> str:
    with main.SessionLocal() as db:
        conn = PlatformConnection(tenant_id=t["id"], client_code=T.CL, platform="shopify", status="active")
        db.add(conn)
        db.flush()
        o = main.OMSOrder(tenant_id=t["id"], external_ref=f"PL-{t['slug']}", client_code=T.CL, channel="shopify", ship_to_name="x",
                          ship_to_country="DE", source_connection_id=conn.id, status="shipped")
        db.add(o)
        db.flush()
        db.add(Package(tenant_id=t["id"], order_id=o.id, package_no="P1", tracking_no=f"JJDPL{t['slug']}".upper(), carrier="dhl",
                       status="handed_over"))
        task = PlatformTask(tenant_id=t["id"], connection_id=conn.id, kind="confirm_shipment", order_id=o.id, status=status)
        db.add(task)
        db.commit()
        return task.id


def _spy(monkeypatch) -> list:
    calls = []

    class Spy:
        changed = False

        def confirm_shipment(self, *a, **kw):
            calls.append(a)

    monkeypatch.setattr(platforms, "adapter_for", lambda conn: Spy())
    return calls


def test_platform_task_retry_and_runner_never_push_outside_own_stock(monkeypatch):
    calls = _spy(monkeypatch)
    t = T.make_tenant("p3hub", "hub")
    failed = _queued_push(t, "failed")
    r = client.post(f"/api/v2/platform-tasks/{failed}/retry", headers=t["H"]["admin"])
    assert r.status_code == 409 and r.json()["detail"] == main.OWN_STOCK_OFF, r.text
    pending_t = T.make_tenant("p3hub2", "hub")
    pending = _queued_push(pending_t, "pending")
    with main.SessionLocal() as db:
        assert platforms.run_platform_tasks(db, pending_t["id"]) == {"done": 0, "failed": 0, "skipped": "own_stock_off"}
    assert calls == []
    with main.SessionLocal() as db:  # the tasks are left as they were (nothing retried, nothing marked done)
        assert db.get(PlatformTask, failed).status == "failed" and db.get(PlatformTask, failed).attempts == 0
        assert db.get(PlatformTask, pending).status == "pending" and db.get(PlatformTask, pending).attempts == 0
    # own stock (switch on): the retry pushes as before
    s = T.make_tenant("p3stock", "stock")
    task = _queued_push(s, "failed")
    assert T.api(s, "POST", f"/api/v2/platform-tasks/{task}/retry")["done"] == 1 and len(calls) == 1


# ── wms-4: the report is read only ─────────────────────────────────────────────────────

def _fresh_wms_db(path: str) -> dict:
    """A WMS database built by this release's models: one hub warehouse, its admin, one old seller fee."""
    engine = create_engine(f"sqlite:///{path}")
    main.Base.metadata.create_all(engine)
    with Session(engine) as db:
        tenant = main.Tenant(slug=f"ro-{RUN}", name="Read only", wms_mode="hub", erp_warehouse_code="RO1")
        db.add(tenant)
        db.flush()
        db.add(main.User(tenant_id=tenant.id, username="admin", display_name="admin", role="admin", password_hash=main.pwd.hash(T.PW)))
        fee = FeeEntry(tenant_id=tenant.id, client_code=T.CL, fee_code="inbound_unit", quantity=1, unit_price_minor=100,
                       amount_minor=100, occurred_on=date.today(), dedupe_key=f"ro:{RUN}")
        db.add(fee)
        db.commit()
        out = {"slug": tenant.slug, "fee_id": fee.id, "tenant_id": tenant.id}
    engine.dispose()
    with sqlite3.connect(path) as con:  # an older schema: a column this release added is not there yet
        con.execute("ALTER TABLE wms_packages DROP COLUMN box_label")
    return out


def _snapshot(path: str) -> tuple:
    with sqlite3.connect(path) as con:
        schema = sorted(con.execute("SELECT type, name, sql FROM sqlite_master").fetchall(), key=lambda r: (r[0], r[1]))
        data = list(con.iterdump())
    return schema, data


def test_mode_switch_report_changes_neither_schema_nor_data():
    tmp = tempfile.mkdtemp(prefix="wms-ro-")
    path = os.path.join(tmp, "prod.db")
    made = _fresh_wms_db(path)
    before = _snapshot(path)
    env = {k: v for k, v in os.environ.items() if not k.startswith("WMS_")}
    env.update({"DATABASE_URL": f"sqlite:///{path}", "WMS_JWT_SECRET": "x" * 40, "WMS_ENCRYPTION_KEY": os.environ["WMS_ENCRYPTION_KEY"],
                "WMS_DISABLE_MONITOR": "1", "WMS_ALLOW_STOCK": "1",
                # everything main used to do at import when these are set: new tenant + admin, password reset, demo seed
                "WMS_BOOTSTRAP_TENANT": f"boot-{RUN}", "WMS_BOOTSTRAP_ADMIN": "boot", "WMS_BOOTSTRAP_PASSWORD": "Boot-password-123",
                "WMS_ADMIN_RESET_ONCE": "1", "WMS_ADMIN_RESET_PASSWORD": "Reset-password-123", "WMS_ADMIN_RESET_USER": "admin",
                "WMS_INSTANCE_SLUG": made["slug"], "WMS_SEED_DEMO_DATA_ON_BOOT": "1"})
    r = subprocess.run([sys.executable, SCRIPT, "--json"], capture_output=True, text=True, timeout=180, env=env, cwd=tmp)
    after = _snapshot(path)
    assert after[0] == before[0], "the report changed the schema"
    assert after[1] == before[1], "the report changed data"
    assert r.returncode == 1, (r.returncode, r.stdout[-2000:], r.stderr[-3000:])  # 1 = open items (the old fee)
    rows = json.loads(r.stdout)  # only the report on stdout (no bootstrap / reset / seed messages)
    fees = next(x for x in rows if x["slug"] == made["slug"])["items"]["unreconciled_fees"]
    assert fees["count"] == 1 and fees["fee_ids"] == [made["fee_id"]]
    # the text report lists the fee id too
    r = subprocess.run([sys.executable, SCRIPT, "--slug", made["slug"]], capture_output=True, text=True, timeout=180, env=env, cwd=tmp)
    assert r.returncode == 1 and made["fee_id"] in r.stdout and "要作废的费用 id" in r.stdout, r.stdout + r.stderr
    assert _snapshot(path) == before
    shutil.rmtree(tmp, ignore_errors=True)


def test_skip_bootstrap_import_does_not_touch_the_database():
    tmp = tempfile.mkdtemp(prefix="wms-skip-")
    path = os.path.join(tmp, "none.db")
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{path}", "WMS_SKIP_BOOTSTRAP": "1", "WMS_DISABLE_MONITOR": "1"}
    r = subprocess.run([sys.executable, "-c", "import main"], capture_output=True, text=True, timeout=120, env=env, cwd=WMS_DIR)
    assert r.returncode == 0, r.stderr[-2000:]
    assert not os.path.exists(path), "importing main with WMS_SKIP_BOOTSTRAP=1 opened (created) the database"
    shutil.rmtree(tmp, ignore_errors=True)


def _report_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("mode_switch_report_ro", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_report_session_is_read_only_on_sqlite_and_postgresql():
    script = _report_module()
    tmp = tempfile.mkdtemp(prefix="wms-ro2-")
    path = os.path.join(tmp, "ro.db")
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE x (a INTEGER)")
    engine = script.read_only_engine(f"sqlite:///{path}")
    with Session(bind=engine) as db:
        assert db.execute(text("SELECT count(*) FROM x")).scalar() == 0
        with pytest.raises(OperationalError, match="readonly"):
            db.execute(text("INSERT INTO x VALUES (1)"))
    engine.dispose()
    pg = script.read_only_engine("postgresql+psycopg://u:p@127.0.0.1:1/wms")  # not connected: only how it is set up
    assert pg.dialect.name == "postgresql" and len(pg.dispatch.begin) == 1
    seen = []
    for fn in pg.dispatch.begin:  # the one listener: SET TRANSACTION READ ONLY at the start of every transaction
        fn(type("Conn", (), {"exec_driver_sql": lambda self, sql: seen.append(sql)})())
    assert seen == ["SET TRANSACTION READ ONLY"]
    shutil.rmtree(tmp, ignore_errors=True)


# ── wms-5: void the old seller fees outside own stock ──────────────────────────────────

def _old_fee(tid: str, n: int = 1) -> list:
    ids = []
    with main.SessionLocal() as db:
        for i in range(n):
            fee = FeeEntry(tenant_id=tid, client_code=T.CL, fee_code="inbound_unit", quantity=1, unit_price_minor=100 + i,
                           amount_minor=100 + i, occurred_on=date.today(), dedupe_key=f"old:{tid}:{i}")
            db.add(fee)
            db.flush()
            ids.append(fee.id)
        db.commit()
    return ids


def test_admin_voids_old_seller_fees_outside_own_stock_and_the_report_lists_their_ids():
    t = T.make_tenant("p5hub", "hub")
    T.api(t, "POST", "/api/v2/clients", json={"code": T.CL, "name": "Owner X"}, expect=201)
    ids = _old_fee(t["id"], 2)
    me = T.api(t, "GET", "/api/v1/me")
    assert me["own_stock"] is False and me["open_fees"] == 2
    assert T.api(t, "GET", "/api/v1/me", "worker")["open_fees"] == 0  # the list is admin only
    listed = T.api(t, "GET", "/api/v2/fees/unreconciled")
    assert sorted(r["id"] for r in listed) == sorted(ids) and all(r["label"] for r in listed)
    assert client.get("/api/v2/fees/unreconciled", headers=t["H"]["worker"]).status_code == 403
    # the report and the mode switch exception name the ids
    with main.SessionLocal() as db:
        item = modeswitch.tenant_items(db, t["id"])["unreconciled_fees"]
        row = modeswitch.tenant_report(db, db.get(main.Tenant, t["id"]))
    assert sorted(item["fee_ids"]) == sorted(ids) and item["count"] == 2
    text_report = modeswitch.render_text([row])
    assert all(i in text_report for i in ids) and "要作废的费用 id" in text_report and "fee_ids=" not in text_report
    assert all(i in modeswitch.fee_ids_note(item) for i in ids) and modeswitch.fee_ids_note({"count": 1}) == ""
    # a reason is required; with one the fee is voided and the list shrinks to nothing
    T.api(t, "POST", f"/api/v2/fees/{ids[0]}/void", json={"reason": ""}, expect=422)
    T.api(t, "POST", f"/api/v2/fees/{ids[0]}/void", json={}, expect=422)
    for fid in ids:
        T.api(t, "POST", f"/api/v2/fees/{fid}/void", json={"reason": "0.10 上线：WMS 不再向卖家收费"})
    assert T.api(t, "GET", "/api/v2/fees/unreconciled") == [] and T.api(t, "GET", "/api/v1/me")["open_fees"] == 0
    # own stock: the billing page is there, so no separate list
    s = T.make_tenant("p5stock", "stock")
    _old_fee(s["id"])
    assert T.api(s, "GET", "/api/v1/me")["open_fees"] == 0


def test_mode_switch_exception_names_the_fee_ids(monkeypatch):
    monkeypatch.setenv("WMS_PLATFORM_KEY", T.PKEY)
    monkeypatch.setenv("WMS_ALLOW_STOCK", "0")
    slug = f"os-p5put-{RUN}"
    T.put(slug, wms_mode="hub", warehouse_code="OSP5")
    with main.SessionLocal() as db:
        tid = db.scalar(select(main.Tenant.id).where(main.Tenant.slug == slug))
    ids = _old_fee(tid)
    switched = T.put(slug, wms_mode="labour", warehouse_code="OSP5")
    assert switched["mode_switch_report"]["items"]["unreconciled_fees"]["fee_ids"] == ids
    with main.SessionLocal() as db:
        msg = db.scalar(select(WmsException.message).where(WmsException.tenant_id == tid, WmsException.category == "mode_switch_open_items"))
    assert ids[0] in msg, msg


LAUNCH = """
const t = H.page({routes: D.routes});
t.load('v2.js'); t.load('icons.js'); t.load('launch.js');
const side = t.document.createElement('nav'); side.id = 'side'; t.document.body.appendChild(side);
const out = {};
for (const [name, me, admin] of D.cases) {
  t.run('W.me = ' + JSON.stringify(me) + ';');
  await t.ctx.LAUNCH.init(admin, () => {}); await t.settle();
  out[name] = side.innerHTML.includes('data-v="feevoid"');
}
return out;
"""


@needs_node
def test_console_menu_shows_the_fee_void_list_only_while_old_fees_exist_outside_own_stock():
    cases = [["hub_with_fees", {"role": "admin", "own_stock": False, "open_fees": 2}, True],
             ["hub_without", {"role": "admin", "own_stock": False, "open_fees": 0}, True],
             ["stock", {"role": "admin", "own_stock": True, "open_fees": 0}, True],
             ["worker", {"role": "worker", "own_stock": False, "open_fees": 2}, False]]
    out = node(LAUNCH, {"routes": [{"path": "/api/v2/ui-layout/console", "body": {"layout": None}}], "cases": cases})
    assert out == {"hub_with_fees": True, "hub_without": False, "stock": False, "worker": False}, out


@needs_node
def test_console_fee_void_view_requires_a_reason_and_keeps_the_flow_block():
    fee = {"id": "F1", "occurred_on": "2026-10-01", "client_code": T.CL, "label": "入库（件）", "ref_no": "ASN-1", "amount_minor": 120,
           "currency": "EUR", "status": "posted", "statement_id": None}
    routes = [{"path": "/api/v2/fees/unreconciled", "body": [fee]}, {"method": "POST", "path": "/api/v2/fees/F1/void", "body": fee}]
    out = console_view("feevoid", ("views.feevoid = async () =>", "function voidFee(r)"), routes,
                       {"role": "admin", "own_stock": False, "open_fees": 3}, "作废", reasons=["", "ab", "0.10 上线：WMS 不再收费"])
    assert "wguide" in out["html"] and "待作废的卖家费用" in out["html"] and "F1" in out["html"]
    assert out["me"]["open_fees"] == 1 and out["sideRendered"] == 1  # the menu follows the real count
    assert out["steps"] == [0, 0, 1], out["steps"]  # no POST without a reason (or with < 3 characters)
    assert ["POST", "/api/v2/fees/F1/void", {"reason": "0.10 上线：WMS 不再收费"}] in out["after"]
    assert any("作废原因" in m for m, ok in out["toasts"] if not ok)


# ── wms-6: v1 shipment state ─────────────────────────────────────────────────────────────

def test_v1_shipment_with_a_tracking_number_and_no_label_is_tracking_only_outside_own_stock():
    t = T.make_tenant("p6hub", "hub")
    T.api(t, "POST", "/api/v2/clients", json={"code": T.CL, "name": "Owner X"}, expect=201)
    T.api(t, "PUT", "/api/v2/skus", json={"client_code": T.CL, "sku": "SKU-V1", "title": "x", "barcode": f"9{RUN}V"})
    o = T.api(t, "POST", "/api/v1/oms/orders", expect=201, json={"external_ref": f"V1-{RUN}", "client_code": T.CL,
              "ship_to_name": "Max", "lines": [{"sku": "SKU-V1", "quantity": 1}]})
    with main.SessionLocal() as db:
        db.get(main.OMSOrder, o["id"]).status = "picked"
        db.commit()
    path = f"/api/v1/oms/orders/{o['id']}/shipments"
    tracked = T.api(t, "POST", path, expect=201, json={"shipment_ref": f"S1-{RUN}", "tracking_no": "JJD000111", "label_format": "zpl"})
    assert tracked["state"] == "tracking_only" and not tracked["label_content"]
    bare = T.api(t, "POST", path, expect=201, json={"shipment_ref": f"S2-{RUN}", "label_format": "zpl"})
    assert bare["state"] == "awaiting_label"
    labelled = T.api(t, "POST", path, expect=201, json={"shipment_ref": f"S3-{RUN}", "tracking_no": "JJD000333",
                                                         "label_format": "zpl", "label_content": "^XA^FDw^FS^XZ"})
    assert labelled["state"] == "label_ready"
