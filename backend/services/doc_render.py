"""
渊博579 HR V7 — 文书模板渲染

模板语法（纯文本，易于 HR 编辑）：
  # 标题 / ## 小节标题
  空行分段；**粗体**；--- 分页
  {{key}}            自动填充（见 AUTO_FIELDS），未知的 key 成为需要 HR 填写的字段
  {{key|标签}}       同上，并给出填写表单里显示的标签
输出：HTML 预览、DOCX（可在 Word 中继续修改）。
"""
from __future__ import annotations
import html
import io
import re
from backend.services.access import business_date
from datetime import date
from typing import Optional

PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*(?:\|\s*([^}]*?)\s*)?\}\}")

AUTO_FIELDS = {
    "employee.name": "员工姓名", "employee.emp_no": "工号", "employee.birth_date": "出生日期",
    "employee.nationality": "国籍", "employee.address": "住址", "employee.phone": "电话",
    "employee.tax_id": "税号", "employee.social_security_no": "社保号", "employee.iban": "IBAN",
    "employee.position": "岗位", "employee.grade": "职级", "employee.hourly_rate": "当前时薪",
    "employee.primary_warehouse": "主仓库", "employee.join_date": "入职日期", "employee.leave_date": "离职日期",
    "contract.contract_no": "合同编号", "contract.start_date": "合同开始", "contract.end_date": "合同结束",
    "contract.probation_end": "试用期结束", "contract.weekly_hours": "每周工时", "contract.hourly_rate": "合同时薪",
    "contract.vacation_days": "年假天数", "contract.position": "合同岗位", "contract.warehouse_code": "工作地点（仓库）",
    "contract.notice_period": "解约期", "contract.signed_date": "签署日期",
    "company.name": "公司名称", "company.address": "公司地址", "company.representative": "公司代表",
    "today": "今天日期",
    # 集团文书：签约公司与对方
    "entity.name": "我方公司", "entity.address": "我方地址", "entity.register": "我方商业登记", "entity.representative": "我方代表",
    "entity.vat_id": "我方 USt-IdNr.", "entity.aueg_permit": "我方派遣许可", "entity.iban": "我方 IBAN", "entity.bic": "我方 BIC",
    "counterparty.name": "对方公司", "counterparty.address": "对方地址", "counterparty.register": "对方商业登记",
    "counterparty.representative": "对方代表", "counterparty.vat_id": "对方 USt-IdNr.",
}


def fmt_value(v) -> str:
    if v is None:
        return ""
    if isinstance(v, date):
        return v.strftime("%d.%m.%Y")
    if isinstance(v, float):
        s = f"{v:,.2f}" if v % 1 else f"{int(v):,}"
        return s.replace(",", "X").replace(".", ",").replace("X", ".")  # German number format
    return str(v)


def fields_of(body: str) -> list[dict]:
    """Ordered unique placeholders: [{key, label, auto}]"""
    seen, out = set(), []
    for m in PLACEHOLDER.finditer(body or ""):
        key, label = m.group(1), m.group(2)
        if key in seen:
            continue
        seen.add(key)
        out.append({"key": key, "label": label or AUTO_FIELDS.get(key, key), "auto": key in AUTO_FIELDS,
                    "optional": _optional(label)})
    return out


def build_context(employee, contract, settings: dict) -> dict:
    ctx = {"today": fmt_value(business_date())}
    for k in ("name", "emp_no", "birth_date", "nationality", "address", "phone", "tax_id", "social_security_no",
              "iban", "position", "grade", "hourly_rate", "primary_warehouse", "join_date", "leave_date"):
        ctx[f"employee.{k}"] = fmt_value(getattr(employee, k, None)) if employee is not None else ""
    for k in ("contract_no", "start_date", "end_date", "probation_end", "weekly_hours", "hourly_rate",
              "vacation_days", "position", "warehouse_code", "notice_period", "signed_date"):
        ctx[f"contract.{k}"] = fmt_value(getattr(contract, k, None)) if contract is not None else ""
    # 职位表: the position is printed with its German title (services/positions.title_de)
    from backend.services.positions import title_of
    for prefix, row in (("employee", employee), ("contract", contract)):
        if row is not None and getattr(row, "position", None):
            ctx[f"{prefix}.position"] = fmt_value(title_of(row))
    ctx["company.name"] = settings.get("company_name", "")
    ctx["company.address"] = settings.get("company_address", "")
    ctx["company.representative"] = settings.get("company_representative", "")
    return ctx


def _optional(label) -> bool:
    """{{key|… (optional)}} / （可选）: may stay empty."""
    return bool(label) and ("optional" in label.lower() or "可选" in label)


def fill(body: str, ctx: dict, values: dict) -> tuple[str, list[str]]:
    """Replace placeholders. Explicit values override auto values. Returns (text, missing_keys)."""
    missing: list[str] = []

    def rep(m):
        key = m.group(1)
        v = values.get(key)
        if v in (None, ""):
            v = ctx.get(key, "")
        if v in (None, ""):
            if _optional(m.group(2)):
                return ""
            missing.append(key)
            return f"[{m.group(2) or AUTO_FIELDS.get(key, key)}]"
        return str(v)

    return PLACEHOLDER.sub(rep, body or ""), sorted(set(missing))


def _blocks(text: str):
    """Yield (kind, content): h1/h2/p/pagebreak."""
    para: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.strip() == "---":
            if para:
                yield "p", "\n".join(para); para = []
            yield "pagebreak", ""
        elif line.startswith("## "):
            if para:
                yield "p", "\n".join(para); para = []
            yield "h2", line[3:].strip()
        elif line.startswith("# "):
            if para:
                yield "p", "\n".join(para); para = []
            yield "h1", line[2:].strip()
        elif not line.strip():
            if para:
                yield "p", "\n".join(para); para = []
        else:
            para.append(line)
    if para:
        yield "p", "\n".join(para)


_BOLD = re.compile(r"\*\*(.+?)\*\*")


def to_html(text: str) -> str:
    out = []
    for kind, content in _blocks(text):
        esc = _BOLD.sub(r"<b>\1</b>", html.escape(content)).replace("\n", "<br>")
        if kind == "h1":
            out.append(f"<h1>{esc}</h1>")
        elif kind == "h2":
            out.append(f"<h2>{esc}</h2>")
        elif kind == "pagebreak":
            out.append('<hr class="pb">')
        else:
            out.append(f"<p>{esc}</p>")
    return "\n".join(out)


def to_docx(text: str, title: Optional[str] = None) -> bytes:
    from docx import Document
    from docx.enum.text import WD_BREAK
    from docx.shared import Pt, Cm

    doc = Document()
    sec = doc.sections[0]
    sec.left_margin = sec.right_margin = Cm(2.5)
    sec.top_margin = sec.bottom_margin = Cm(2)
    style = doc.styles["Normal"]
    style.font.name = "Arial"
    style.font.size = Pt(10.5)
    if title:
        doc.core_properties.title = title
    for kind, content in _blocks(text):
        if kind == "h1":
            doc.add_heading(content, level=1)
        elif kind == "h2":
            doc.add_heading(content, level=2)
        elif kind == "pagebreak":
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        else:
            p = doc.add_paragraph()
            lines = content.split("\n")
            for i, line in enumerate(lines):
                pos = 0
                for m in _BOLD.finditer(line):
                    if m.start() > pos:
                        p.add_run(line[pos:m.start()])
                    p.add_run(m.group(1)).bold = True
                    pos = m.end()
                if pos < len(line):
                    p.add_run(line[pos:])
                if i < len(lines) - 1:
                    p.add_run().add_break()
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ── PDF ────────────────────────────────────────────────────────────────
def _pdf_markup(content: str, cjk_font: str, cjk_re) -> str:
    """Paragraph markup for reportlab: escape, CJK runs in the embedded font, **bold** → <b>, newline → <br/>."""
    from xml.sax.saxutils import escape
    parts = []
    for part in cjk_re.split(escape(content or "")):
        if not part:
            continue
        parts.append(f'<font name="{cjk_font}">{part}</font>' if cjk_re.fullmatch(part) else part)
    out = "".join(parts).replace("\n", "<br/>")
    return _BOLD.sub(r"<b>\1</b>", out)


def to_pdf(text: str, title: Optional[str] = None, letterhead: Optional[dict] = None) -> bytes:
    """A4 PDF (2.5 cm margins) with the same block grammar as to_docx: # h1 / ## h2 / paragraphs with **bold** / --- page break.

    Latin text is set in Helvetica, CJK runs switch to the embedded CJK font registered by finance_pdf, so Chinese and
    German umlauts both render in every viewer. ``letterhead`` ({name, address, register, …}) is printed at the top of
    page 1; every page gets a "Seite N" footer. Empty text yields a valid (blank) PDF.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.lib import fonts as rl_fonts
    from reportlab.platypus import HRFlowable, PageBreak, Paragraph, SimpleDocTemplate, Spacer
    from backend.services.finance_pdf import CJK_FONT, GREY, LINE, _CJK

    # <b> inside a CJK run must resolve to a face: map bold / italic of the CJK font onto itself (once, idempotent)
    try:
        rl_fonts.tt2ps(CJK_FONT, 1, 0)
    except ValueError:
        for b in (0, 1):
            for i in (0, 1):
                rl_fonts.addMapping(CJK_FONT, b, i, CJK_FONT)

    base = ParagraphStyle("tpl_base", fontName="Helvetica", fontSize=10.5, leading=15, spaceAfter=6)
    sty = {
        "p": base,
        "h1": ParagraphStyle("tpl_h1", parent=base, fontName="Helvetica-Bold", fontSize=15, leading=19, spaceBefore=4, spaceAfter=8),
        "h2": ParagraphStyle("tpl_h2", parent=base, fontName="Helvetica-Bold", fontSize=12, leading=16, spaceBefore=8, spaceAfter=4),
        "lh": ParagraphStyle("tpl_lh", parent=base, fontSize=8, leading=10, textColor=GREY, spaceAfter=0),
        "lh_name": ParagraphStyle("tpl_lh_name", parent=base, fontName="Helvetica-Bold", fontSize=9, leading=11, spaceAfter=1),
    }
    mk = lambda s: _pdf_markup(s, CJK_FONT, _CJK)  # noqa: E731

    story: list = []
    if letterhead:
        name = letterhead.get("name") or letterhead.get("company_name") or ""
        address = (letterhead.get("address") or letterhead.get("company_address") or "").replace("\n", " · ")
        register = letterhead.get("register") or letterhead.get("company_register") or ""
        extra = " · ".join(str(x) for x in (letterhead.get("phone"), letterhead.get("email"), letterhead.get("vat_id")) if x)
        lines = [(name, "lh_name"), (address, "lh"), (register, "lh"), (extra, "lh")]
        if any(v for v, _ in lines):
            story += [Paragraph(mk(v), sty[s]) for v, s in lines if v]
            story += [Spacer(1, 0.2 * cm), HRFlowable(width="100%", thickness=0.6, color=LINE, spaceAfter=0.6 * cm)]
    for kind, content in _blocks(text or ""):
        if kind == "pagebreak":
            story.append(PageBreak())
        else:
            story.append(Paragraph(mk(content), sty.get(kind, base)))
    if not story:
        story.append(Spacer(1, 1))

    foot_title = (title or "")[:90]

    def _footer(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(LINE)
        canvas.line(2.5 * cm, 1.9 * cm, A4[0] - 2.5 * cm, 1.9 * cm)
        canvas.setFillColor(GREY)
        canvas.setFont("Helvetica", 7.5)
        canvas.drawRightString(A4[0] - 2.5 * cm, 1.3 * cm, f"Seite {doc.page}")
        if foot_title:
            canvas.setFont(CJK_FONT if _CJK.search(foot_title) else "Helvetica", 7.5)
            canvas.drawString(2.5 * cm, 1.3 * cm, foot_title)
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2.5 * cm, rightMargin=2.5 * cm, topMargin=2.5 * cm, bottomMargin=2.5 * cm,
                            title=title or "", author=(letterhead or {}).get("name") or (letterhead or {}).get("company_name") or "")
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()
