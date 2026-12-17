"""现场基础教材（18 章）：SOP 库里的「教材」模板。

The chapters (containers, time limits, CMR, customs papers, carton marks per platform, parcel carriers, handling and
dangerous-goods marks, fulfilment packing, industrial trucks, safety signs, pallets, racks, label printers and label
stock) were written for the training game 莱茵渡 (repo ird-app, www/handbook-*.js) and are kept here as data:
backend/seed/handbook_chapters.json, rebuilt with `node scripts/import_handbook.mjs <ird-app/www>`.

They are seeded exactly like the reverse-handling templates (backend/seed/reverse_sops.py): once per code, as working
copies WITHOUT any revision, inactive, created by sop_revisions.TEMPLATE_AUTHOR — so no worker sees, acknowledges or is
gated by a chapter until an editor reviews it and publishes it (SOP › 审核模板 › 保存并发布). The Temu / TikTok / European
marketplace chapters in particular describe what a warehouse usually meets, not an official platform specification, and
carrier limits change: review against the customer's current inbound requirements before publishing.

Body: the ordinary shenyisop-v1 structure plus one extra key, "handbook" = {id, n, sum, blocks}. Readers render the
blocks (frontend/src/components/Handbook.jsx); "steps" carries the chapter's on-site rules so everything that reads
steps (the editor, the WMS downlink, contract C2) keeps working. Block kinds: p, ul, tb, fig, warn, tip, terms, photo,
src — see BLOCK_KINDS and validate_handbook()."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

MARKER_KEY = "handbook_sop_templates_seeded"
AUDIENCE = ["worker", "team_leader", "sup", "warehouse_manager", "wh"]
DATA = Path(__file__).with_name("handbook_chapters.json")
BLOCK_KINDS = {"p", "ul", "tb", "fig", "warn", "tip", "terms", "photo", "src"}
MAX_BLOCKS = 200
MAX_HANDBOOK_CHARS = 200_000
# chapter id → SOP category (safety chapters are published as 安全相关 by the editor's choice of change class)
CATEGORY = {"sign": "safety", "sym": "safety", "ffz": "safety", "ds": "quality",
            "pal": "onboarding", "rack": "onboarding", "prn": "onboarding", "paper": "onboarding"}
TEMPLATE_NOTE = ("状态：系统模板（教材）。图是结构示意，不是真实标签；平台和承运商的规定会变，表里的数字以当期官方要求和客户入仓要求为准。"
                 "审核、按现场情况修改并发布后，员工才看得到。")


@lru_cache(maxsize=1)
def chapters() -> list[dict]:
    """The chapters of the data file; none when the file is missing or unreadable — teaching material must never stop
    a startup (a source-only copy of the app has no data files)."""
    try:
        data = json.loads(DATA.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def code_of(ch: dict) -> str:
    return f"SOP-HB-{int(ch['n']):02d}"


def _step_title(text: str) -> str:
    head = re.split(r"[：。；]", text, maxsplit=1)[0].strip()
    return head if len(head) <= 30 else head[:29] + "…"


def steps_of(ch: dict) -> list[dict]:
    """The chapter's on-site rules (its bullet lists) as SOP steps; a chapter without bullets gets one reading step."""
    out = []
    for block in ch["blocks"]:
        if block and block[0] == "ul":
            for text in block[1]:
                out.append({"key": f"hb-{ch['id']}-{len(out) + 1}", "title": _step_title(text), "instruction": text,
                            "check": "", "evidence": ""})
    if not out:
        out.append({"key": f"hb-{ch['id']}-1", "title": "读完本章", "instruction": ch["sum"], "check": "", "evidence": ""})
    return out[:100]


def content_json(ch: dict) -> str:
    return json.dumps({"format": "shenyisop-v1", "intro": f"{ch['sum']}\n{TEMPLATE_NOTE}", "steps": steps_of(ch),
                       "flowchart": [], "audience_roles": AUDIENCE,
                       "handbook": {"id": ch["id"], "n": ch["n"], "sum": ch["sum"], "blocks": ch["blocks"]}},
                      ensure_ascii=False)


def templates() -> list[dict]:
    return [{"code": code_of(ch), "title": f"教材 {int(ch['n']):02d}　{ch['title']}", "category": CATEGORY.get(ch["id"], "process"),
             "description": ch["sum"], "content": content_json(ch)} for ch in chapters()]


def template_codes() -> list[str]:
    return [code_of(ch) for ch in chapters()]


def validate_handbook(hb) -> str | None:
    """Why this "handbook" value of a SOP body cannot be saved, or None when it can."""
    if not isinstance(hb, dict) or not isinstance(hb.get("blocks"), list):
        return "教材内容格式不对：需要 blocks 列表"
    blocks = hb["blocks"]
    if not blocks or len(blocks) > MAX_BLOCKS:
        return f"教材需要 1 至 {MAX_BLOCKS} 个内容块"
    for b in blocks:
        if not isinstance(b, list) or len(b) < 2 or b[0] not in BLOCK_KINDS:
            return "教材里有不认识的内容块"
        kind = b[0]
        if kind in ("p", "warn", "tip") and not isinstance(b[1], str):
            return "教材的段落必须是文字"
        if kind in ("ul", "photo") and not (isinstance(b[1], list) and all(isinstance(x, str) for x in b[1])):
            return "教材的列表必须是文字列表"
        if kind == "tb" and not all(isinstance(r, list) and all(isinstance(c, str) for c in r) for r in b[1:]):
            return "教材的表格每行必须是文字列表"
        if kind in ("terms", "src") and not (isinstance(b[1], list) and all(
                isinstance(r, list) and all(isinstance(c, str) for c in r) for r in b[1])):
            return "教材的用语表和来源必须是文字列表"
        if kind == "src" and any(len(r) != 2 or not re.match(r"https?://", r[1]) for r in b[1]):
            return "教材的来源链接必须以 http(s):// 开头"
        if kind == "fig" and not (isinstance(b[1], str) and re.fullmatch(r"[a-z0-9]{1,24}", b[1])):
            return "教材的示意图名称无效"
    if len(json.dumps(hb, ensure_ascii=False)) > MAX_HANDBOOK_CHARS:
        return "教材内容太长"
    return None


def seed_handbook_sop_templates(db: Session) -> int:
    """Create the chapters that were never seeded (by code) as unpublished, inactive working copies. Returns how many
    were added. Same rules as seed_reverse_sop_templates: an existing document is never touched, a code seeded once is
    never created again, a concurrent startup skips. Caller commits."""
    from backend.models.personnel import SopDocument
    from backend.models.system_setting import SystemSetting
    from backend.services.sop_revisions import TEMPLATE_AUTHOR

    marker = db.scalar(select(SystemSetting).where(SystemSetting.key == MARKER_KEY).with_for_update())
    if marker is None:
        try:
            with db.begin_nested():
                marker = SystemSetting(key=MARKER_KEY, value="[]", updated_by="系统")
                db.add(marker)
                db.flush()
        except IntegrityError:
            return 0   # another process is seeding right now
    try:
        done = set(json.loads(marker.value or "[]"))
    except (TypeError, ValueError):
        done = set()
    existing = {c.strip().upper() for c in db.scalars(select(SopDocument.code).where(SopDocument.code.is_not(None))).all() if c}
    added = 0
    for t in templates():
        code = t["code"]
        if code in done:
            continue
        done.add(code)
        if code in existing:
            continue
        db.add(SopDocument(title=t["title"], category=t["category"], language="zh", warehouse_code=None,
                           description=t["description"], content=t["content"], version="—", code=code, required=False,
                           is_active=False, created_by=TEMPLATE_AUTHOR))
        added += 1
    marker.value = json.dumps(sorted(done), ensure_ascii=False)
    db.flush()
    return added
