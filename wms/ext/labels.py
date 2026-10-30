"""Label templates and printer-language output (标签模板 / 多品牌打印机).

A template is described once in millimetres (text, 1-D barcode, QR, line) and rendered to:
  · ZPL  — Zebra, and the ZPL emulations of Honeywell (ZSim), SATO (SZPL), Citizen, Godex (GZPL),
           Toshiba TEC, Printronix, Brother TD-4 series
  · TSPL — TSC, and TSPL-compatible Xprinter / Gprinter / HPRT / iDPRT / Munbyn
  · EPL2 — legacy Zebra LP/TLP 2824/2844 and Godex/Eltron EPL emulation
  · DPL  — Datamax-O'Neil / Honeywell DPL printers
  · HTML — any printer with an OS driver (Brother QL, DYMO, Rollo, laser A4 sheets); one page per label
EPL2 and DPL have no dependable QR command across firmware, so QR fields fall back to Code 128 of
the same text there (scanners return identical data).

Every print is recorded; printing the same label set again is a reprint and needs a reason.
"""
from __future__ import annotations

import html
import math
from typing import Any, Optional

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from main import User, current_user, db_session, require_roles
from ext.barcode import barcode_svg, qr_modules, qr_svg, validate_code
from ext.common import as_dict, bad
from ext.models import LabelPrintJob, PrinterProfile

router = APIRouter(prefix="/api/v2", tags=["wms labels"])

LANGUAGES = {"zpl": "ZPL II", "tspl": "TSPL/TSPL2", "epl": "EPL2", "dpl": "DPL", "html": "HTML / PDF (系统驱动)"}
DPIS = {203, 300, 600}

# brand → (default language, other supported languages, note)
BRANDS: dict[str, tuple[str, list[str], str]] = {
    "zebra": ("zpl", ["epl", "html"], "ZPL 原生；LP/TLP 2824/2844 等老机型用 EPL"),
    "honeywell": ("zpl", ["dpl", "html"], "PC/PM/PX 系列开启 ZSim（ZPL 仿真）；Datamax 系机型用 DPL"),
    "datamax": ("dpl", ["zpl", "html"], "Datamax-O'Neil：DPL 原生，部分机型支持 ZPL 仿真"),
    "intermec": ("zpl", ["epl", "html"], "Intermec PC/PM 系列：ZSim / ESim 仿真"),
    "sato": ("zpl", ["html"], "SATO CL4NX/WS 系列：开启 SZPL 仿真"),
    "tsc": ("tspl", ["zpl", "epl", "html"], "TSC：TSPL 原生，TE/TTP 系列支持 ZPL/EPL 仿真"),
    "godex": ("zpl", ["epl", "html"], "Godex：GZPL/GEPL 仿真（原生 EZPL 未实现）"),
    "citizen": ("zpl", ["dpl", "html"], "Citizen CL-S 系列：Cross-Emulation 自动识别 ZPL/DPL"),
    "brother": ("html", ["zpl"], "QL 系列走系统驱动（HTML/PDF）；TD-4 系列支持 ZPL 仿真"),
    "toshiba_tec": ("zpl", ["html"], "Toshiba TEC B-EX/B-FV：ZPL 仿真（原生 TPCL 未实现）"),
    "printronix": ("zpl", ["html"], "Printronix T 系列：ZPL 仿真"),
    "xprinter": ("tspl", ["html"], "Xprinter：TSPL 兼容"),
    "gprinter": ("tspl", ["html"], "Gprinter（佳博）：TSPL 兼容"),
    "hprt": ("tspl", ["html"], "HPRT（汉印）：TSPL 兼容"),
    "idprt": ("tspl", ["html"], "iDPRT：TSPL 兼容"),
    "munbyn": ("tspl", ["html"], "Munbyn：TSPL 兼容 / 系统驱动"),
    "dymo": ("html", [], "DYMO：系统驱动"),
    "rollo": ("html", [], "Rollo：系统驱动"),
    "other": ("html", ["zpl", "tspl", "epl", "dpl"], "其它：优先系统驱动，或选择打印机支持的语言"),
}


# ── Template definitions (mm) ────────────────────────────────────────────────

def _t(x, y, h, text, bold=False):
    return {"t": "text", "x": x, "y": y, "h": h, "text": str(text), "bold": bold}


def _b(x, y, w, h, kind, data, hr=False):
    return {"t": "bar", "x": x, "y": y, "w": w, "h": h, "kind": kind, "data": data, "hr": hr}


def _q(x, y, size, data, fallback=None):
    """``fallback`` (x, y, w, h) places the Code 128 used by printer languages without QR."""
    return {"t": "qr", "x": x, "y": y, "size": size, "data": data, "fb": fallback}


def _line(x, y, w, h):
    return {"t": "box", "x": x, "y": y, "w": w, "h": h}


def _clip(text: Any, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def tpl_fnsku(d):
    code = validate_code("fnsku", d["code"])
    els = [_b(2, 1.5, 46, 11, "code128", code), _t(4, 13.5, 2.6, code, True), _t(4, 17, 2.1, _clip(d.get("title"), 30)),
           _t(4, 20.5, 2.1, d.get("condition") or "New")]
    if d.get("origin"):
        els.append(_t(30, 20.5, 2.1, d["origin"]))
    return 50, 25, els


def tpl_ean13(d):
    code = validate_code("ean13", d["code"])
    return 50, 25, [_b(3, 1.5, 44, 13, "ean13", code), _t(10, 15.5, 2.8, code, True), _t(3, 20, 2.1, _clip(d.get("title") or d.get("sku"), 30))]


def tpl_upca(d):
    code = validate_code("upca", d["code"])
    return 50, 25, [_b(3, 1.5, 44, 13, "upca", code), _t(10, 15.5, 2.8, code, True), _t(3, 20, 2.1, _clip(d.get("title") or d.get("sku"), 30))]


def tpl_wfs(d):
    code = validate_code("gtin", d["code"])
    kind = "upca" if len(code) == 12 else ("ean13" if len(code) == 13 else "code128")
    return 50, 25, [_b(3, 1.5, 44, 13, kind, code), _t(10, 15.5, 2.8, code, True), _t(3, 20, 2.1, _clip(d.get("title"), 30))]


def tpl_temu(d):
    code = validate_code("code128", d["code"])
    return 50, 30, [_b(2, 1.5, 46, 11, "code128", code), _t(4, 13.5, 2.6, code, True), _t(4, 17.5, 2.1, _clip(d.get("title"), 30)),
                    _t(4, 21.5, 2.1, _clip(d.get("spec"), 30)), _t(4, 25.5, 2.4, d.get("origin") or "Made in China", True)]


def tpl_sku(d):
    code = validate_code("code128", d["code"])
    return 50, 25, [_b(2, 1.5, 46, 11, "code128", code), _t(4, 13.5, 2.6, code, True), _t(4, 17.5, 2.1, _clip(d.get("title"), 30))]


def tpl_warning(d):
    lines = d.get("lines") or ["WARNING: To avoid danger of suffocation,", "keep this plastic bag away from babies",
                               "and children. Do not use this bag in", "cribs, beds, carriages or playpens.",
                               "This bag is not a toy."]
    return 50, 25, [_t(2, 2 + i * 4.2, 2.3, _clip(x, 44), i == 0) for i, x in enumerate(lines[:5])]


def tpl_pallet(d):
    """托唛 100×100: destination and pallet number large, QR = container|dest|pallet."""
    code = validate_code("code128", d["code"])
    els = [_t(4, 4, 5, f"DEST {_clip(d.get('dest'), 14)}", True), _t(62, 5, 3, _clip(d.get("date"), 12)),
           _line(3, 11, 94, 0.5), _t(4, 14, 3, "CONTAINER"), _t(4, 18, 5, _clip(d.get("container"), 16), True),
           _t(4, 27, 3, "PALLET"), _t(4, 31, 8, _clip(d.get("pallet"), 10), True),
           _t(4, 46, 3, "BOXES"), _t(4, 50, 6, d.get("boxes") or "______", True)]
    if d.get("cbm"):
        els.append(_t(4, 60, 4, f"CBM {d['cbm']}"))
    if d.get("client"):
        els.append(_t(4, 66, 3.5, f"CLIENT {_clip(d['client'], 18)}"))
    els += [_q(58, 40, 38, code, (3, 71, 94, 12)), _line(3, 84, 94, 0.5), _t(4, 87, 3, _clip(code, 46))]
    return 100, 100, els


def tpl_carton(d):
    """箱唛 100×100: ASN, carton number, SKU, quantity; QR = ASN|C001|SKU|qty."""
    code = validate_code("code128", d["code"])
    els = [_t(4, 4, 4, f"ASN {_clip(d.get('asn'), 22)}", True), _t(4, 10, 3.5, f"CLIENT {_clip(d.get('client'), 20)}"),
           _line(3, 15, 94, 0.5), _t(4, 18, 3, "CARTON"), _t(4, 22, 9, _clip(d.get("carton"), 8), True),
           _t(4, 34, 3, "SKU"), _t(4, 38, 5, _clip(d.get("sku"), 16), True), _t(4, 47, 3, "QTY"),
           _t(4, 51, 8, d.get("qty") or "", True), _q(58, 40, 38, code, (3, 71, 94, 12)), _line(3, 84, 94, 0.5), _t(4, 87, 3, _clip(code, 46))]
    if d.get("of"):
        els.append(_t(62, 22, 5, d["of"], True))
    return 100, 100, els


def tpl_location(d):
    code = validate_code("code128", d["code"])
    return 75, 25, [_t(3, 2, 8, code, True), _b(2, 12, 71, 11, "code128", code)]


TEMPLATES: dict[str, tuple[str, Any]] = {
    "fnsku": ("Amazon FNSKU 商品标 50×25", tpl_fnsku),
    "ean13": ("EAN-13 商品标 50×25", tpl_ean13),
    "upca": ("UPC-A 商品标 50×25", tpl_upca),
    "wfs": ("Walmart WFS GTIN 商品标 50×25", tpl_wfs),
    "temu": ("TEMU 商品标 50×30（货号条码 + 产地）", tpl_temu),
    "sku": ("SKU Code128 商品标 50×25", tpl_sku),
    "warning": ("防窒息警示标 50×25", tpl_warning),
    "pallet": ("托唛 100×100（二维码）", tpl_pallet),
    "carton": ("箱唛 100×100（二维码）", tpl_carton),
    "location": ("库位标 75×25", tpl_location),
}


# ── Renderers ────────────────────────────────────────────────────────────────

def _dots(mm: float, dpi: int) -> int:
    return int(round(mm * dpi / 25.4))


def _ascii(text: str) -> str:
    return "".join(c if 32 <= ord(c) < 127 else ("." if c == "…" else "?") for c in text)


def _zpl(w, h, els, dpi, copies, darkness):
    s = lambda v: _ascii(v).replace("^", " ").replace("~", " ")  # noqa: E731
    out = ["^XA", "^CI28", f"^PW{_dots(w, dpi)}", f"^LL{_dots(h, dpi)}", "^LH0,0"]
    if darkness:
        out.append(f"~SD{max(0, min(30, darkness)):02d}")
    for e in els:
        x, y = _dots(e["x"], dpi), _dots(e["y"], dpi)
        if e["t"] == "text":
            hh = _dots(e["h"], dpi)
            out.append(f"^FO{x},{y}^A0N,{hh},{int(hh * (1.0 if e['bold'] else 0.85))}^FD{s(e['text'])}^FS")
        elif e["t"] == "bar":
            hh = _dots(e["h"], dpi)
            module = max(1, int(_dots(e["w"], dpi) / (113 if e["kind"] in ("ean13", "upca") else 11 * (len(e["data"]) + 4))))
            if e["kind"] == "ean13":
                out.append(f"^FO{x},{y}^BY{module}^BEN,{hh},N,N^FD{e['data'][:12]}^FS")
            elif e["kind"] == "upca":
                out.append(f"^FO{x},{y}^BY{module}^BUN,{hh},N,N,Y^FD{e['data'][:11]}^FS")
            else:
                out.append(f"^FO{x},{y}^BY{module}^BCN,{hh},N,N,N^FD{s(e['data'])}^FS")
        elif e["t"] == "qr":
            mag = max(1, min(10, _dots(e["size"], dpi) // (qr_modules(e["data"]) + 2)))
            out.append(f"^FO{x},{y}^BQN,2,{mag}^FDMA,{s(e['data'])}^FS")
        elif e["t"] == "box":
            bw, bh = _dots(e["w"], dpi), _dots(e["h"], dpi)
            out.append(f"^FO{x},{y}^GB{bw},{max(bh, 1)},{max(1, min(bw, bh))}^FS")
    out.append(f"^PQ{copies}")
    out.append("^XZ")
    return "\n".join(out)


def _tspl(w, h, els, dpi, copies, darkness):
    s = lambda v: _ascii(v).replace('"', "'")  # noqa: E731
    out = [f"SIZE {w} mm,{h} mm", "GAP 2 mm,0 mm", "DIRECTION 1", "REFERENCE 0,0"]
    if darkness:
        out.append(f"DENSITY {max(0, min(15, darkness))}")
    out.append("CLS")
    for e in els:
        x, y = _dots(e["x"], dpi), _dots(e["y"], dpi)
        if e["t"] == "text":
            mult = max(1, round(_dots(e["h"], dpi) / 24))
            out.append(f'TEXT {x},{y},"3",0,{mult},{mult},"{s(e["text"])}"')
        elif e["t"] == "bar":
            kind = {"ean13": "EAN13", "upca": "UPCA"}.get(e["kind"], "128")
            data = e["data"][:12] if e["kind"] == "ean13" else (e["data"][:11] if e["kind"] == "upca" else s(e["data"]))
            module = max(1, int(_dots(e["w"], dpi) / (113 if kind != "128" else 11 * (len(e["data"]) + 4))))
            out.append(f'BARCODE {x},{y},"{kind}",{_dots(e["h"], dpi)},0,0,{module},{module * 2},"{data}"')
        elif e["t"] == "qr":
            cell = max(1, min(10, _dots(e["size"], dpi) // (qr_modules(e["data"]) + 2)))
            out.append(f'QRCODE {x},{y},M,{cell},A,0,"{s(e["data"])}"')
        elif e["t"] == "box":
            out.append(f"BAR {x},{y},{_dots(e['w'], dpi)},{max(1, _dots(e['h'], dpi))}")
    out.append(f"PRINT 1,{copies}")
    return "\n".join(out)


def _epl(w, h, els, dpi, copies, darkness):
    s = lambda v: _ascii(v).replace("\\", "/").replace('"', "'")  # noqa: E731
    out = ["", "N", f"q{_dots(w, dpi)}", f"Q{_dots(h, dpi)},{_dots(2, dpi)}"]
    if darkness:
        out.append(f"D{max(0, min(15, darkness))}")
    for e in els:
        x, y = _dots(e["x"], dpi), _dots(e["y"], dpi)
        if e["t"] == "text":
            mult = max(1, round(_dots(e["h"], dpi) / 20))
            out.append(f'A{x},{y},0,4,{mult},{mult},N,"{s(e["text"])}"')
        elif e["t"] in ("bar", "qr"):
            kind = {"ean13": "E30", "upca": "UA0"}.get(e.get("kind"), "1")
            data = e["data"][:12] if e.get("kind") == "ean13" else (e["data"][:11] if e.get("kind") == "upca" else s(e["data"]))
            height = _dots(e.get("h") or e["size"] * 0.4, dpi)
            width = _dots(e.get("w") or e["size"] + 30, dpi)
            module = max(1, int(width / (113 if kind != "1" else 11 * (len(data) + 4))))
            out.append(f'B{x},{y},0,{kind},{module},{module * 2},{height},N,"{data}"')
        elif e["t"] == "box":
            out.append(f"LO{x},{y},{_dots(e['w'], dpi)},{max(1, _dots(e['h'], dpi))}")
    out.append(f"P{copies}")
    return "\n".join(out) + "\n"


def _dpl(w, h, els, dpi, copies, darkness):
    """DPL in metric mode: row/column in 0.1 mm measured from the label's bottom-left."""
    s = lambda v: _ascii(v).replace("\x02", " ")  # noqa: E731
    out = ["\x02L", "m", "D11", "PG"]
    if darkness:
        out.append(f"H{max(0, min(30, darkness)):02d}")
    for e in els:
        col = int(e["x"] * 10)
        if e["t"] == "text":
            row = int((h - e["y"] - e["h"]) * 10)
            pt = max(4, int(e["h"] * 2.85))
            out.append(f"1911A{pt:02d}{row:04d}{col:04d}{s(e['text'])}")
        elif e["t"] in ("bar", "qr"):
            bh = e.get("h") or e["size"] * 0.4
            row = int((h - e["y"] - bh) * 10)
            kind = {"ean13": "F", "upca": "B"}.get(e.get("kind"), "E")
            data = e["data"][:12] if e.get("kind") == "ean13" else (e["data"][:11] if e.get("kind") == "upca" else s(e["data"]))
            out.append(f"1{kind}22{min(999, int(bh * 10)):03d}{row:04d}{col:04d}{data}")
        elif e["t"] == "box":
            row = int((h - e["y"] - e["h"]) * 10)
            out.append(f"1X11000{row:04d}{col:04d}l{int(e['w'] * 10):04d}{max(1, int(e['h'] * 10)):04d}")
    out.append(f"Q{copies:04d}")
    out.append("E")
    return "\r\n".join(out) + "\r\n"


def _qr_fallback(e: dict, label_w: float) -> dict:
    if e["t"] != "qr":
        return e
    x, y, w, h = e.get("fb") or (2, e["y"], label_w - 4, min(12, e["size"]))
    return _b(x, y, w, h, "code128", e["data"])


def _svg(w, h, els):
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" height="{h}mm" viewBox="0 0 {w} {h}" '
             f'style="display:block;background:#fff"><g fill="#000">']
    for e in els:
        if e["t"] == "text":
            weight = "700" if e["bold"] else "400"
            parts.append(f'<text x="{e["x"]}" y="{e["y"] + e["h"]}" font-size="{e["h"] * 1.3:.2f}" font-weight="{weight}" '
                         f'font-family="Arial, Helvetica, sans-serif">{html.escape(e["text"])}</text>')
        elif e["t"] == "bar":
            parts.append(barcode_svg(e["kind"], e["data"], e["x"], e["y"], e["w"], e["h"]))
        elif e["t"] == "qr":
            parts.append(qr_svg(e["data"], e["x"], e["y"], e["size"]))
        elif e["t"] == "box":
            parts.append(f'<rect x="{e["x"]}" y="{e["y"]}" width="{e["w"]}" height="{e["h"]}"/>')
    parts.append("</g></svg>")
    return "".join(parts)


def _html(labels: list[tuple[float, float, list]], title: str) -> str:
    w, h = labels[0][0], labels[0][1]
    pages = "".join(f'<div class="lbl">{_svg(*x)}</div>' for x in labels)
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title><style>'
            f'@page{{size:{w}mm {h}mm;margin:0}}html,body{{margin:0;padding:0}}'
            f'.lbl{{width:{w}mm;height:{h}mm;overflow:hidden;page-break-after:always;break-after:page}}'
            f'@media screen{{body{{background:#ddd;padding:10px}}.lbl{{margin:0 auto 10px;box-shadow:0 1px 4px #0004}}}}'
            f'</style></head><body onload="setTimeout(function(){{window.print()}},300)">{pages}</body></html>')


def render(template: str, items: list[dict], language: str = "html", dpi: int = 203, copies: int = 1,
           darkness: int = 0, title: str = "labels") -> tuple[str, str]:
    """Render one label per item (each printed ``copies`` times). Returns (content, media type)."""
    if template not in TEMPLATES:
        bad(422, f"Unknown label template {template}")
    if language not in LANGUAGES:
        bad(422, f"Unknown printer language {language}")
    if dpi not in DPIS:
        bad(422, "dpi must be 203, 300 or 600")
    if not items:
        bad(422, "Nothing to print")
    built = []
    for item in items:
        try:
            built.append(TEMPLATES[template][1](item))
        except ValueError as exc:
            bad(422, str(exc))
    if language == "html":
        expanded = [b for b in built for _ in range(copies)]
        return _html(expanded, title), "text/html; charset=utf-8"
    if language in ("epl", "dpl"):
        built = [(w, h, [_qr_fallback(e, w) for e in els]) for w, h, els in built]
    fn = {"zpl": _zpl, "tspl": _tspl, "epl": _epl, "dpl": _dpl}[language]
    return "".join(fn(w, h, els, dpi, copies, darkness) for w, h, els in built), "text/plain; charset=utf-8"


def resolve_output(db: Session, tenant_id: str, profile_id: str = "", language: str = "", dpi: int = 0) -> tuple[str, int, int]:
    """Explicit language/dpi win; else the given or default printer profile; else HTML."""
    profile = None
    if profile_id:
        profile = db.scalar(select(PrinterProfile).where(PrinterProfile.id == profile_id, PrinterProfile.tenant_id == tenant_id))
        if profile is None:
            bad(404, "Printer profile not found")
    elif not language:
        profile = db.scalar(select(PrinterProfile).where(PrinterProfile.tenant_id == tenant_id,
            PrinterProfile.is_default.is_(True), PrinterProfile.active.is_(True)))
    lang = language or (profile.language if profile else "html")
    return lang, dpi or (profile.dpi if profile else 203), profile.darkness if profile else 0


def record_print(db: Session, user: User, ref_type: str, ref_id: str, template: str, language: str, dpi: int,
                 labels: int, *, code: str = "", reason: str = "", require_reason: bool = True) -> LabelPrintJob:
    """First print is free; any later print of the same ref+template is a reprint and needs a reason
    (callers that track reprints per unit themselves pass ``require_reason=False``)."""
    earlier = db.scalar(select(LabelPrintJob.id).where(LabelPrintJob.tenant_id == user.tenant_id,
        LabelPrintJob.ref_type == ref_type, LabelPrintJob.ref_id == ref_id, LabelPrintJob.template == template).limit(1))
    if earlier and require_reason and not reason.strip():
        bad(409, "These labels were printed before; give a reason for the reprint (补打原因)")
    job = LabelPrintJob(tenant_id=user.tenant_id, ref_type=ref_type, ref_id=ref_id, template=template, code=code[:200],
        language=language, dpi=dpi, labels=labels, reprint=bool(earlier), reason=reason.strip()[:300], created_by=user.id)
    db.add(job)
    db.flush()
    return job


def label_response(content: str, media: str, job: Optional[LabelPrintJob], filename: str) -> Response:
    ext = {"text/html; charset=utf-8": "html"}.get(media, "prn")
    headers = {"Content-Disposition": f'inline; filename="{filename}.{ext}"'}
    if job:
        headers["X-Print-Job"] = job.id
    return Response(content, media_type=media, headers=headers)


# ── API ──────────────────────────────────────────────────────────────────────

@router.get("/labels/meta")
def label_meta(user: User = Depends(current_user)):
    return {"templates": [{"code": k, "name": v[0]} for k, v in TEMPLATES.items()],
            "languages": [{"code": k, "name": v} for k, v in LANGUAGES.items()], "dpi": sorted(DPIS),
            "brands": [{"code": k, "default_language": v[0], "languages": [v[0], *v[1]], "note": v[2]} for k, v in BRANDS.items()]}


class PrinterIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    brand: str
    model: str = Field(default="", max_length=80)
    language: str = ""
    dpi: int = 203
    darkness: int = Field(default=0, ge=0, le=30)
    is_default: bool = False
    active: bool = True


@router.get("/printers")
def list_printers(user: User = Depends(current_user), db: Session = Depends(db_session)):
    return [as_dict(x) for x in db.scalars(select(PrinterProfile).where(PrinterProfile.tenant_id == user.tenant_id)
                                           .order_by(PrinterProfile.name)).all()]


@router.put("/printers")
def upsert_printer(body: PrinterIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if body.brand not in BRANDS:
        bad(422, f"Unknown brand; choose one of {', '.join(BRANDS)}")
    default_lang, others, _ = BRANDS[body.brand]
    language = body.language or default_lang
    if language not in [default_lang, *others]:
        bad(422, f"{body.brand} printers are supported with {', '.join([default_lang, *others])}, not {language}")
    if body.dpi not in DPIS:
        bad(422, "dpi must be 203, 300 or 600")
    row = db.scalar(select(PrinterProfile).where(PrinterProfile.tenant_id == user.tenant_id, PrinterProfile.name == body.name))
    if row is None:
        row = PrinterProfile(tenant_id=user.tenant_id, name=body.name)
        db.add(row)
    row.brand, row.model, row.language, row.dpi, row.darkness = body.brand, body.model, language, body.dpi, body.darkness
    row.active, row.is_default = body.active, body.is_default
    if body.is_default:
        for other in db.scalars(select(PrinterProfile).where(PrinterProfile.tenant_id == user.tenant_id,
                                                             PrinterProfile.name != body.name)).all():
            other.is_default = False
    db.commit()
    return as_dict(row)


class PreviewIn(BaseModel):
    template: str
    data: dict[str, Any] = Field(default_factory=dict)
    language: str = "html"
    dpi: int = 203
    copies: int = Field(default=1, ge=1, le=500)


@router.post("/labels/preview")
def preview_label(body: PreviewIn, user: User = Depends(current_user)):
    """Test print / preview of any template with given data (not recorded)."""
    content, media = render(body.template, [body.data], body.language, body.dpi, body.copies, title=body.template)
    return Response(content, media_type=media)


@router.get("/labels/jobs")
def list_print_jobs(ref_type: str = "", ref_id: str = "", user: User = Depends(require_roles("admin", "worker")),
                    db: Session = Depends(db_session)):
    stmt = select(LabelPrintJob).where(LabelPrintJob.tenant_id == user.tenant_id)
    if ref_type:
        stmt = stmt.where(LabelPrintJob.ref_type == ref_type)
    if ref_id:
        stmt = stmt.where(LabelPrintJob.ref_id == ref_id)
    return [as_dict(x) for x in db.scalars(stmt.order_by(LabelPrintJob.created_at.desc()).limit(500)).all()]


def copies_with_spare(quantity: int, spare_pct: float) -> int:
    return max(quantity, int(math.ceil(quantity * (1 + max(0.0, spare_pct) / 100))))
