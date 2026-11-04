"""退货逐件 R1 复核修复, lane U (WMS screens): the PDA, the console and the client portal follow the W1a / W1b server rules.

  · 快速质检 (pda.html, console returns modal): no 销毁 option; the use state is required; the server's booked_as / warning is
    shown (no confirm() about an opened restock: the server books B-stock itself); not offered for returns of a work package.
  · PDA inspection: lock and data are never preset; a storage device must choose its data state, a lockable one its lock;
    sealed_no_data only for sealed units; lock_state is left out when not chosen (the server keeps 未查).
  · PDA disposition: refused choices are disabled with the server's reason, b_stock vs restock is explained,
    sop_checks_confirmed is sent once every SOP tick is set; server texts stay on screen; a concurrent change reloads the unit.
  · Approval dialog: approval_ref (admin records the client's written approval), the four-eyes rule, the ESPR exemption select.
  · Client portal: label photos are not shown (403 → placeholder); notes / internal notes / employee numbers are staff columns.
  · Admin: 周抽检轨迹 CSV button; the grade-standard editor keeps sellable_disposition and the storage / lockable categories.
The page code is checked as served, the small PDA helpers run under node, and the keys the screens read are checked against
the server (contract)."""
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from ext.models import Client, ReturnOrder  # noqa: E402

SLUG = f"ret-ui-{uuid.uuid4().hex[:6]}"
client = TestClient(main.app)
H: dict = {}
S: dict = {}
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + os.urandom(64)).decode()
IMEI = "356938035643809"


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        t = main.Tenant(slug=SLUG, name="Return UI WH", erp_warehouse_code="RUI")
        db.add(t)
        db.flush()
        for username, role, cc in [("admin", "admin", ""), ("cl", "client", "UI-CL")]:
            db.add(main.User(tenant_id=t.id, username=username, display_name=username.upper(), role=role, client_code=cc,
                             password_hash=main.pwd.hash("Password-123456!")))
        db.add(Client(tenant_id=t.id, code="UI-CL", name="UI client", balance_minor=1_000_000))
        db.add(main.SKU(tenant_id=t.id, sku="UI-PHONE", title="phone", client_code="UI-CL", declared_value_minor=20000))
        for code, zone in (("RET-UI", "returns"), ("QUA-UI", "quarantine")):
            db.add(main.WarehouseLocation(tenant_id=t.id, code=code, zone_type=zone))
        db.commit()
        S["tid"] = t.id
    for name in ("admin", "cl"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}


# ── reading the served page code ─────────────────────────────────────────────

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


def stmt(src: str, start: str) -> str:
    """One statement from `start` to the first ';' that ends a line."""
    i = src.index(start)
    return src[i:src.index(";\n", i) + 1]


def page(path: str) -> str:
    r = client.get(path)
    assert r.status_code == 200, path
    return r.text


# ── 快速质检 ──────────────────────────────────────────────────────────────────

def test_quick_qc_never_offers_destroy_and_shows_how_the_server_booked_it():
    qc = block(page("/pda"), "function inspect(rt")
    assert 'value="destroy"' not in qc and "销毁</option>" not in qc, "the PDA quick QC must not offer 销毁"
    assert 'id="use"' in qc and "use_state: use" in qc and "if (!use)" in qc  # the use state is required
    assert "confirm(" not in qc  # the server books an opened restock as B-stock: no confirm() any more
    assert "booked_as" in qc and "r.warning" in qc and "B 品" in qc
    modal = block(page("/console"), "function inspect(r)")
    assert 'value="destroy"' not in modal and "销毁</option>" not in modal, "the console QC modal must not offer 销毁"
    assert 'name="use_state"' in modal and "if (!b.use_state)" in modal and "confirm(" not in modal
    assert "booked_as" in modal and "x.warning" in modal


def test_quick_qc_is_not_offered_for_returns_of_a_work_package():
    js = page("/static/pda-returns.js")
    assert "const perUnitOnly = ret => !!(ret && ret.per_unit_only)" in js  # return_dict.per_unit_only (no work-order search)
    station = block(js, "async function station(")
    i = station.index("${pkg ?")
    assert 'id="ruLegacy"' in station[i:] and "只能逐件处理" in station[i:]
    returns = block(page("/console"), "views.returns = async () =>")
    assert "/api/v2/work-orders?limit=2000" in returns and "pkg[r.id] ?" in returns
    assert "act('质检', () => inspect(r))" in returns.split("pkg[r.id] ?", 1)[1]  # 质检 only on the no-package branch


# ── PDA unit steps ───────────────────────────────────────────────────────────

def test_pda_inspection_and_test_never_preset_the_lock_or_the_data_state():
    js = page("/static/pda-returns.js")
    inspect = block(js, "function inspectForm(")
    assert "|| 'none'" not in inspect and "lock_state: $('#ruLock').value" not in inspect
    assert "if (lock) body.lock_state = lock" in inspect  # left out = the server keeps 未查
    assert "needLock() && !lock" in inspect and "storage() && !data" in inspect and "sealed_no_data" in inspect
    assert "先判断有没有存储" in inspect and "先查锁" in inspect
    test = block(js, "function testForm(")
    assert "|| 'none'" not in test and "if ($('#ruLock').value) body.lock_state" in test
    assert "u.use_state === 'sealed'" in test  # sealed_no_data only offered for sealed units
    # a <select> has no .select(): the PDA's fail() would throw on it
    assert not re.search(r"fail\(\$\('#(ruLock|ruData|use)'\)", js + page("/pda"))


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_pda_lock_and_data_helpers_under_node():
    js = page("/static/pda-returns.js")
    code = "\n".join([stmt(js, "const realLock ="), stmt(js, "const hasStorage ="), stmt(js, "const lockNeeded ="),
                      stmt(js, "const KEEP_DATA ="), block(js, "function dataOptions(")])
    meta = {"data_states": {"no_storage": "没有存储", "pending_wipe": "待擦除", "wiped": "已擦除（有证书）", "media_destroyed": "存储已销毁",
                            "sealed_no_data": "未开封（没开过机，没有个人数据）"}}
    probe = f"""const META = {json.dumps(meta, ensure_ascii=False)}; const esc = s => String(s);
{code}
const std = {{content: {{storage_categories: ['phone'], lockable_categories: ['phone'], lock_check_skip_sealed: true}}}};
console.log(JSON.stringify({{
  usedPhone: dataOptions('used', true, '', ''), sealedPhone: dataOptions('sealed', true, '', ''),
  apparel: dataOptions('used', false, '', ''), keepWiped: dataOptions('used', true, '', 'wiped'),
  staleSealed: dataOptions('used', true, 'sealed_no_data', 'sealed_no_data'), chosen: dataOptions('used', true, 'pending_wipe', ''),
  lockUsedPhone: lockNeeded(std, 'phone', '', 'used'), lockSealedPhone: lockNeeded(std, 'phone', '', 'sealed'),
  lockApparel: lockNeeded(std, 'apparel', '', 'used'), lockImei: lockNeeded(std, 'other', '{IMEI}', 'used'),
  storageImei: hasStorage(std, 'other', '{IMEI}'), storageApparel: hasStorage(std, 'apparel', ''),
  realUnknown: realLock('unknown'), realEmpty: realLock(''), realNone: realLock('none')}}));"""
    r = subprocess.run(["node", "-e", probe], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    # a storage device: no '' choice (only a disabled 请选), no sealed_no_data unless sealed
    assert '<option value="" disabled selected>' in out["usedPhone"] and 'value="sealed_no_data"' not in out["usedPhone"]
    assert 'value="no_storage"' in out["usedPhone"] and 'value="pending_wipe"' in out["usedPhone"]
    assert 'value="sealed_no_data"' in out["sealedPhone"]
    assert '<option value="" selected>' in out["apparel"] and "disabled" not in out["apparel"]
    assert "不改" in out["keepWiped"] and "disabled" not in out["keepWiped"]
    assert 'value="sealed_no_data"' not in out["staleSealed"] and '<option value="" disabled selected>' in out["staleSealed"]
    assert 'value="pending_wipe" selected' in out["chosen"]
    assert out["lockUsedPhone"] is True and out["lockSealedPhone"] is False and out["lockApparel"] is False and out["lockImei"] is True
    assert out["storageImei"] is True and out["storageApparel"] is False
    assert out["realUnknown"] == "" and out["realEmpty"] == "" and out["realNone"] == "none"


def test_pda_disposition_sends_sop_confirmation_and_explains_b_stock():
    js = page("/static/pda-returns.js")
    disp = block(js, "function dispositionForm(")
    assert "sop_checks_confirmed: confirmed()" in disp
    assert "req.sop_checks" in disp  # the server's checks are ticked here when the SOP panel shows none
    assert "d.blocked ? 'disabled'" in disp and "不能选：" in disp  # refused choices: disabled, with the server's reason
    assert "channelNote(u, std)" in disp
    note = block(js, "function channelNote(")
    assert "UWG" in note and "B 品" in note and "冻结" in note
    done = block(js, "function doneView(")
    assert "d === 'b_stock'" in done and "不生成上架任务" in done and "重新定处置" in done and "approval_ref" in done
    assert "battery_qualification_required" in done
    battery = block(js, "function batteryView(")
    assert "req.allowed_dispositions" in battery and "d.blocked" in battery and "持 BATTERY 资质的人" in battery
    run = block(js, "async function stepRun(")
    assert "RACE.test(msg)" in run and "unitView(u.id)" in run and "#ruErr" in run and "r.warning" in run
    assert "刚被另一个操作改过" in js and "全新" not in js


# ── console / client portal ──────────────────────────────────────────────────

def test_approval_dialog_records_the_written_approval_four_eyes_and_espr():
    ru = page("/static/ru.js")
    ap = block(ru, "RU.approve = (u, after) =>")
    assert "approval_ref: ref" in ap and 'id="apRef"' in ap and "admin && ref.length < 3" in ap
    assert "espr_exemption:" in ap and "META.espr_exemptions" in ap and "espr_categories" in ap
    assert "四眼原则" in ap and "u.dispositioned_by_id === W.me.id" in ap
    assert "不能写我方 WMS 账号的名字" in ap
    assert "KrWG § 23" in ru and "ESPR 销毁禁令约束" in ru
    approvals = block(ru, "RU.approvals = async () =>")
    assert "'approval_ref', '书面批准编号'" in approvals and "ESPR 例外依据" in approvals


def test_unit_detail_label_photo_placeholder_staff_columns_and_cancel_fees():
    ru = page("/static/ru.js")
    det = block(ru, "RU.detail = async id =>")
    assert "W.loadPhotos(" not in det and "loadPhotos($('#dlgBody'))" in det
    lp = block(ru, "function loadPhotos(")
    assert "r.status === 403" in lp and "ru-noph" in lp
    assert "e.step_label" in det and "e.staff_note" in det and "e.notes" in det
    staff_cols = det[det.index("...(staff ?"):]
    assert staff_cols.index("e.notes") < staff_cols.index("actor_employee_no")  # notes and staff_note are staff-only columns
    assert "work_done: $('#cxDone').checked" in det and "这些工作已做，照收" in det and "fee_note" in det
    assert "prompt(" not in det
    assert "书面批准编号" in det and "ESPR 例外依据" in det


def test_trail_csv_for_admins_and_editor_keeps_the_new_standard_keys():
    ru = page("/static/ru.js")
    units = block(ru, "RU.units = async () =>")
    assert "isAdmin() ? '<button id=\"ruTrail\"" in units and "周抽检轨迹 CSV" in units
    trail = block(ru, "RU.trail = () =>")
    assert "/api/v2/return-units/trail.csv?" in trail and "p.set('sample'" in trail and 'value="20"' in trail
    editor = block(ru, "RU.editStandard = (std, base) =>")
    assert "sellable_disposition: $(`[data-chs=" in editor
    assert "storage_categories: picked(root, 'storage')" in editor and "lockable_categories: picked(root, 'lockable')" in editor
    assert "lock_check_skip_sealed: $('#seLockSealed').checked" in editor


# ── contract: the keys the screens read ──────────────────────────────────────

def _return() -> str:
    with main.SessionLocal() as db:
        ret = ReturnOrder(tenant_id=S["tid"], rma_no=f"RMA-UI-{uuid.uuid4().hex[:6]}", client_code="UI-CL", source="advice",
                          status="received", received_at=main.utcnow())
        db.add(ret)
        db.commit()
        return ret.id


def photos(*kinds):
    return [api("POST", "/api/v2/photos", expect=201, json={"kind": k, "data_url": JPEG})["id"] for k in kinds]


def test_server_contract_of_the_unit_screens():
    meta = api("GET", "/api/v2/grade-standards/meta")
    assert {"espr_exemptions", "espr_categories", "new_goods_dispositions", "lock_check_dispositions"} <= set(meta)
    assert "sealed_no_data" in meta["data_states"] and "unknown" in meta["lock_states"]
    std = api("GET", "/api/v2/grade-standards/resolve")["content"]
    assert {"storage_categories", "lockable_categories", "lock_check_skip_sealed"} <= set(std)
    assert std["channels"]["used"]["sellable_disposition"] == "b_stock" and std["channels"]["sealed"]["sellable_disposition"] == ""

    ret = _return()
    unit = api("POST", "/api/v2/return-units", expect=201, json={"return_id": ret, "sku": "UI-PHONE", "category": "phone",
               "serials": [{"imei": IMEI}], "photo_ids": photos("outer_box", "parcel_seal")})["units"][0]
    api("POST", f"/api/v2/return-units/{unit['id']}/start")
    body = {"use_state": "used", "accessories_complete": True, "battery_state": "ok", "photo_ids": photos("contents", "serial_plate")}
    r = client.post(f"/api/v2/return-units/{unit['id']}/inspect", headers=H["admin"], json=body)  # no data state: refused
    assert r.status_code == 422 and r.json()["detail"].startswith("先判断有没有存储"), r.text
    u = api("POST", f"/api/v2/return-units/{unit['id']}/inspect", json={**body, "data_state": "pending_wipe"})
    assert u["lock_state"] == "unknown"  # lock_state left out (as the PDA does when nothing is chosen): stays 未查
    req = api("GET", f"/api/v2/return-units/{unit['id']}/requirements")
    for key in ("data_required", "data_problem", "lock_check_required", "sop_checks", "sop_checks_required", "espr_category",
                "battery_qualification_required", "default_disposition", "allowed_dispositions"):
        assert key in req, key
    assert req["data_required"] is True and req["data_problem"] and req["lock_check_required"] is True
    api("POST", f"/api/v2/return-units/{unit['id']}/test", json={"function_result": "pass", "lock_state": "none", "data_state": "wiped",
        "data_certificate_ref": "WIPE-1", "photo_ids": photos("test_record")})
    graded = api("POST", f"/api/v2/return-units/{unit['id']}/grade", json={"grade": "A"})
    assert graded["default_disposition"] == "b_stock"
    req = api("GET", f"/api/v2/return-units/{unit['id']}/requirements")
    by = {d["code"]: d for d in req["allowed_dispositions"]}
    assert by["restock"]["blocked"].startswith("「已使用」的不能回原 SKU 当新品上架") and by["b_stock"]["blocked"] == ""
    assert req["default_disposition"] == "b_stock" and req["data_problem"] == "" and req["sop_checks_required"] is False
    # the PDA sends sop_checks_confirmed (false: this unit has no SOP revision, so nothing to confirm)
    done = api("POST", f"/api/v2/return-units/{unit['id']}/disposition", json={"disposition": "b_stock", "sop_checks_confirmed": False})
    assert done["disposition"] == "b_stock" and "warning" in done
    out = api("POST", f"/api/v2/return-units/{unit['id']}/release", json={})
    assert out["stock_state"] == "hold" and out["putaway_task_id"] is None and "warning" in out
    detail = api("GET", f"/api/v2/return-units/{unit['id']}")
    assert {"approval_ref", "espr_exemption", "espr_exemption_label"} <= set(detail)
    assert all({"step_label", "notes", "staff_note", "actor_employee_no"} <= set(e) for e in detail["events"])
    mine = api("GET", f"/api/v2/return-units/{unit['id']}", who="cl")
    assert all(set(e) == {"step", "step_label", "at", "detail", "photos"} for e in mine["events"])
    assert not {p["kind"] for p in mine["photos"]} & {"outer_box", "shipping_label"}
