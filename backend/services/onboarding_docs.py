"""入职材料收集 (F-47, owner 2026-11-20: 「入职前文件提交阶段也要有个自动工作流一步一步跟着走」).

Until now a new hire's papers and data reached HR outside the system (chat, e-mail, paper) and HR typed them into the
roster. This is the flow for that stage, one case per person:

  1 清单   the case opens when the person is hired (人才库转正, 新建员工) or when HR starts it; only what the roster does
           not have yet is asked for, and the person is told in the language of the account what to hand in until when;
  2 提交   each item is handed in — typed data and photos / PDFs — by the person on the phone, or for the person by
           the manager of the site that takes them on or by HR (owner, 2026-11-20: 「不一定是本人提交，可以由用人仓库的驻仓
           或者人事专员提交」);
  3 核对   HR accepts an item — the data goes into the roster, the files into the personnel file — or sends it back
           with the reason, which the person is told;
  4 跟进   the hourly job reminds the person before and after the date, tells HR when items wait for a check, and
           tells HR and the site when the date has passed (follow_up);
  5 完成   everything required is accepted: the case closes and the two onboarding tasks that mean exactly this check
           (工作资格核验, 工资资料核对) are recorded as done, so 岗前准备 goes on from there.

花名册 is where the data lives (docs/花名册主数据与出入口.md): an item keeps what was typed or photographed only until HR has
checked it; a cancelled case keeps nothing. Only HR sees the values and files — the site sees how far a person is,
and what a site manager hands in for someone is not shown to the site again (it types it, it does not keep it).
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.hr_management import EmployeeOnboardingTask
from backend.models.message import SystemMessage
from backend.models.onboarding_docs import OnboardingCase, OnboardingEvent, OnboardingItem
from backend.models.personnel import EmployeeDocument, EmployeeEvent, FileBlob
from backend.models.user import User
from backend.schemas.employee import PERMIT_TYPES, PERMIT_WORK
from backend.services.access import business_date

SYSTEM = "系统"
OPEN = ("collecting", "checking")
DONE = ("accepted", "not_applicable")
DUE_BEFORE_START = 3            # days before the first day
DUE_AT_LEAST = 3                # … but never less than this many days from the day the list goes out
REMIND_BEFORE = (3, 1, 0)       # days before the date on which the person is reminded
REMIND_AFTER_EVERY = 2          # afterwards every second day …
REMIND_AFTER_TIMES = 5          # … five times, then only HR is told
HR_CHECK_AFTER = timedelta(days=2)   # an item waiting this long for HR's check is brought up again every day
QUIET_BEFORE_HOUR = 8           # nothing is sent before 08:00 site time
MAX_FILES = 3
HIRED_WITHIN = timedelta(days=14)   # a record whose first day is longer ago is an existing employee being entered
FILE_EXT = (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".heic")
NO_PERMIT_DATE = ("not_required", "settlement_permit")   # no end date to give

# code → what is asked. fields: (employee column, kind, required). files: None / "optional" / "permit" (a copy is needed
# unless no permit is required: § 4a Abs. 5 AufenthG has the employer keep one for the time of the employment).
# lenient: may be handed in with a note instead of the number (someone in a first job has no number yet).
ITEMS = {
    "personal": {"label": "个人信息", "fields": (("birth_date", "date", True), ("address", "text", True))},
    "identity": {"label": "身份证件", "fields": (("id_number", "text", True), ("id_valid_until", "date", True)),
                 "files": "optional", "category": "id_doc"},
    "permit": {"label": "居留 / 工作许可", "fields": (("permit_type", "choice", True), ("permit_number", "text", False),
                                               ("permit_valid_until", "date", False)),
               "files": "permit", "category": "work_permit"},
    "tax": {"label": "税号", "fields": (("tax_id", "text", True), ("tax_class", "choice", False)), "lenient": True},
    "social": {"label": "社保号", "fields": (("social_security_no", "text", True),), "lenient": True},
    "health": {"label": "医疗保险", "fields": (("health_insurance", "text", True),), "files": "optional", "category": "other"},
    "bank": {"label": "工资账户", "fields": (("iban", "text", True), ("account_holder", "text", False))},
    "certificates": {"label": "资格证书", "fields": (), "files": "optional", "category": "certificate", "required": False},
}
CHOICES = {"permit_type": PERMIT_TYPES, "tax_class": ("1", "2", "3", "4", "5", "6")}
# the onboarding task that means "HR has checked these items" (services/hr_readiness.REQUIRED_TASKS)
TASK_OF = {"work_authorization": ("identity", "permit"), "payroll_setup": ("tax", "social", "health", "bank")}

LABELS = {   # what the person reads: the language of the account (others: English)
    "zh": {code: spec["label"] for code, spec in ITEMS.items()},
    "de": {"personal": "Persönliche Daten", "identity": "Ausweis / Reisepass", "permit": "Aufenthalts- / Arbeitserlaubnis",
           "tax": "Steuer-ID", "social": "Sozialversicherungsnummer", "health": "Krankenversicherung", "bank": "Bankverbindung",
           "certificates": "Qualifikationsnachweise"},
    "en": {"personal": "Personal details", "identity": "ID card / passport", "permit": "Residence / work permit",
           "tax": "Tax ID", "social": "Social security number", "health": "Health insurance", "bank": "Bank account",
           "certificates": "Certificates"},
    "ar": {"personal": "البيانات الشخصية", "identity": "الهوية / جواز السفر", "permit": "تصريح الإقامة / العمل",
           "tax": "الرقم الضريبي", "social": "رقم التأمين الاجتماعي", "health": "التأمين الصحي", "bank": "الحساب البنكي",
           "certificates": "الشهادات"},
}
TEXT = {
    "invite": {
        "zh": ("请在 {due} 前提交入职材料", "上班前请在手机上提交入职材料，共 {n} 项：{items}。打开「入职材料」就能填写和拍照；不方便的话，可以把材料带给驻仓经理或人事，由他们代交。这些资料只给人事看，用于办理雇佣和工资。"),
        "de": ("Bitte Einstellungsunterlagen bis {due} einreichen", "Bitte reiche vor dem ersten Arbeitstag deine Einstellungsunterlagen am Handy ein, {n} Punkte: {items}. Unter „Einstellungsunterlagen“ kannst du alles eintragen und fotografieren; wenn das nicht geht, bring die Unterlagen zur Lagerleitung oder zur Personalabteilung, die sie für dich einreichen. Die Angaben sieht nur die Personalabteilung; sie werden für das Arbeitsverhältnis und die Lohnabrechnung gebraucht."),
        "en": ("Please hand in your onboarding documents by {due}", "Before your first day, please hand in your onboarding documents on your phone, {n} items: {items}. Open “Onboarding documents” to fill them in and take photos; if that is difficult, bring the documents to your site manager or to HR, who can hand them in for you. Only HR sees this data; it is needed for your employment and payroll."),
        "ar": ("يرجى تقديم مستندات التوظيف قبل {due}", "قبل أول يوم عمل، يرجى تقديم مستندات التوظيف من هاتفك، {n} بنود: {items}. افتح «مستندات التوظيف» للتعبئة والتصوير؛ وإن تعذّر ذلك فأحضر المستندات إلى مدير الموقع أو الموارد البشرية ليقدّموها عنك. هذه البيانات يراها قسم الموارد البشرية فقط وتُستخدم للتوظيف والرواتب."),
    },
    "remind": {
        "zh": ("入职材料还差 {n} 项（{due} 前）", "还没提交：{items}。请尽快在手机上的「入职材料」里提交。"),
        "de": ("Es fehlen noch {n} Einstellungsunterlagen (bis {due})", "Noch nicht eingereicht: {items}. Bitte reiche sie bald unter „Einstellungsunterlagen“ ein."),
        "en": ("{n} onboarding documents still missing (by {due})", "Not handed in yet: {items}. Please hand them in soon under “Onboarding documents”."),
        "ar": ("ما زال ينقص {n} من مستندات التوظيف (قبل {due})", "لم يُقدَّم بعد: {items}. يرجى تقديمها قريباً من «مستندات التوظيف»."),
    },
    "late": {
        "zh": ("入职材料已过期 {days} 天，还差 {n} 项", "还没提交：{items}。材料不齐会影响上班和发工资，请今天在手机上的「入职材料」里提交，有困难请联系人事。"),
        "de": ("Einstellungsunterlagen seit {days} Tagen überfällig, {n} fehlen noch", "Noch nicht eingereicht: {items}. Ohne vollständige Unterlagen verzögern sich Arbeitsbeginn und Lohnzahlung. Bitte reiche sie heute unter „Einstellungsunterlagen“ ein oder melde dich bei der Personalabteilung."),
        "en": ("Onboarding documents {days} days overdue, {n} still missing", "Not handed in yet: {items}. Incomplete documents delay your start and your pay. Please hand them in today under “Onboarding documents”, or contact HR if you need help."),
        "ar": ("مستندات التوظيف متأخرة {days} يوماً، وما زال ينقص {n}", "لم يُقدَّم بعد: {items}. نقص المستندات يؤخر بدء العمل وصرف الراتب. يرجى تقديمها اليوم من «مستندات التوظيف» أو التواصل مع الموارد البشرية."),
    },
    "returned": {
        "zh": ("入职材料被退回：{item}", "人事的说明：{reason}。请改好后在「入职材料」里重新提交。"),
        "de": ("Einstellungsunterlage zurückgegeben: {item}", "Hinweis der Personalabteilung: {reason}. Bitte korrigiere es und reiche es unter „Einstellungsunterlagen“ erneut ein."),
        "en": ("Onboarding document sent back: {item}", "Note from HR: {reason}. Please correct it and hand it in again under “Onboarding documents”."),
        "ar": ("أُعيد مستند التوظيف: {item}", "ملاحظة الموارد البشرية: {reason}. يرجى التصحيح وإعادة التقديم من «مستندات التوظيف»."),
    },
    "complete": {
        "zh": ("入职材料已齐", "你的入职材料人事都核对通过了，谢谢。"),
        "de": ("Einstellungsunterlagen vollständig", "Deine Einstellungsunterlagen wurden von der Personalabteilung geprüft und sind vollständig. Danke."),
        "en": ("Onboarding documents complete", "HR has checked your onboarding documents and they are complete. Thank you."),
        "ar": ("مستندات التوظيف مكتملة", "راجعت الموارد البشرية مستندات توظيفك وهي مكتملة. شكراً."),
    },
}


# ── small helpers ───────────────────────────────────────────────────────────

def utcnow() -> datetime:
    return datetime.utcnow()


def _load(text: Optional[str], fallback):
    try:
        value = json.loads(text) if text else fallback
    except (TypeError, ValueError):
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def required(code: str) -> bool:
    return ITEMS[code].get("required", True)


def _items(db: Session, case: OnboardingCase) -> list[OnboardingItem]:
    rows = {row.code: row for row in db.scalars(select(OnboardingItem).where(OnboardingItem.case_id == case.id)).all()}
    return [rows[code] for code in ITEMS if code in rows]


def _event(db: Session, case: OnboardingCase, actor: str, kind: str, detail: str = "") -> None:
    db.add(OnboardingEvent(case_id=case.id, at=utcnow(), actor=(actor or SYSTEM)[:100], kind=kind, detail=detail[:500] or None))


def _touch(case: OnboardingCase) -> None:
    case.version = (case.version or 0) + 1
    case.updated_at = utcnow()


def account_of(db: Session, employee: Employee) -> Optional[User]:
    account = db.get(User, employee.user_id) if employee.user_id else None
    return account if account is not None and account.is_active else None


def missing(items: list[OnboardingItem]) -> list[OnboardingItem]:
    """What the person still owes: required and not handed in, or sent back."""
    return [row for row in items if row.required and row.status in ("pending", "returned")]


def waiting(items: list[OnboardingItem]) -> list[OnboardingItem]:
    return [row for row in items if row.status == "submitted"]


def stage(items: list[OnboardingItem]) -> str:
    if waiting(items):
        return "checking"
    return "collecting" if missing(items) else "complete"


def _names(lang: str, rows: list[OnboardingItem]) -> str:
    labels = LABELS.get(lang) or LABELS["en"]
    return ("、" if lang == "zh" else ", ").join(labels[row.code] for row in rows)


def _tell_person(db: Session, employee: Employee, kind: str, **values) -> bool:
    account = account_of(db, employee)
    if account is None:
        return False
    lang = account.lang if account.lang in TEXT[kind] else "en"
    if "rows" in values:
        rows = values.pop("rows")
        values.update(items=_names(lang, rows), n=len(rows))
    if "code" in values:
        values["item"] = (LABELS.get(lang) or LABELS["en"])[values.pop("code")]
    subject, body = TEXT[kind][lang]
    db.add(SystemMessage(sender="system", sender_display="入职材料", recipient=account.username, msg_type="task",
                         priority="high" if kind in ("late", "returned") else "normal",
                         subject=subject.format(**values)[:200], body=body.format(**values)))
    return True


def site_managers(db: Session, employee: Employee) -> list[User]:
    """The warehouse managers of the site that takes the person on (they plan the first day and may hand in for them)."""
    if not employee.primary_warehouse:
        return []
    from backend.models.work_job import LiveIssue
    from backend.services.live_issues import site_leads
    probe = LiveIssue(warehouse_code=employee.primary_warehouse, employee_id=employee.id, job_id=None)
    return [lead for lead in site_leads(db, probe) if lead.role == "warehouse_manager"]


def _tell_site(db: Session, employee: Employee, subject: str, body: str, *, urgent: bool = False) -> None:
    for lead in site_managers(db, employee):
        db.add(SystemMessage(sender="system", sender_display="入职材料", msg_type="task", recipient=lead.username,
                             priority="urgent" if urgent else "normal", subject=subject[:200], body=body))


def _tell_hr(db: Session, subject: str, body: str, *, urgent: bool = False, site_of: Optional[Employee] = None) -> None:
    """HR; with site_of also the warehouse managers of the person's site."""
    db.add(SystemMessage(sender="system", sender_display="入职材料", msg_type="task", recipient_role="hr",
                         priority="urgent" if urgent else "normal", subject=subject[:200], body=body))
    if site_of is not None:
        _tell_site(db, site_of, subject, body, urgent=urgent)


def _who(employee: Employee) -> str:
    return f"{employee.name}（{employee.emp_no}）"


# ── what a value may look like ──────────────────────────────────────────────

def tax_id_ok(value: str) -> bool:
    """Steuerliche Identifikationsnummer: 11 digits, not starting with 0, check digit by ISO 7064 MOD 11,10."""
    if not re.fullmatch(r"[1-9]\d{10}", value):
        return False
    product = 10
    for digit in value[:10]:
        total = (int(digit) + product) % 10 or 10
        product = (total * 2) % 11
    return (11 - product) % 10 == int(value[10])


def iban_ok(value: str) -> bool:
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", value):
        return False
    digits = "".join(str(int(ch, 36)) for ch in value[4:] + value[:4])
    return int(digits) % 97 == 1


def _date(value, label: str) -> date:
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError:
        raise HTTPException(400, f"{label}不是有效的日期") from None


def clean(code: str, raw: dict, remark: Optional[str] = None) -> dict:
    """The values of one item as they may be stored (dates as ISO text). Raises 400 with what is wrong."""
    spec, today = ITEMS[code], business_date()
    raw = {key: (value.strip() if isinstance(value, str) else value) for key, value in (raw or {}).items()}
    out: dict = {}
    for name, kind, needed in spec["fields"]:
        value = raw.get(name)
        if value in (None, ""):
            continue
        if kind == "date":
            out[name] = _date(value, FIELD_LABELS[name]).isoformat()
        elif kind == "choice":
            if str(value) not in CHOICES[name]:
                raise HTTPException(400, f"{FIELD_LABELS[name]}不在可选范围里")
            out[name] = str(value)
        else:
            out[name] = str(value)
    if "birth_date" in out and not (date(1930, 1, 1) <= date.fromisoformat(out["birth_date"]) <= today - timedelta(days=14 * 365)):
        raise HTTPException(400, "出生日期不对，请再核对")
    if "address" in out and not (5 <= len(out["address"]) <= 300):
        raise HTTPException(400, "住址请写完整：街道、门牌号、邮编、城市")
    if "id_number" in out:
        out["id_number"] = re.sub(r"\s+", "", out["id_number"]).upper()
        if not (5 <= len(out["id_number"]) <= 40):
            raise HTTPException(400, "证件号不对，请再核对")
    for name in ("id_valid_until", "permit_valid_until"):
        if name in out and not (date(2000, 1, 1) <= date.fromisoformat(out[name]) <= today + timedelta(days=40 * 365)):
            raise HTTPException(400, f"{FIELD_LABELS[name]}不对，请再核对")
    if code == "permit" and out.get("permit_type"):
        if out["permit_type"] == "not_required":
            out = {"permit_type": "not_required"}
        elif out["permit_type"] not in NO_PERMIT_DATE and "permit_valid_until" not in out:
            raise HTTPException(400, "请填写许可的有效期")
        if len(out.get("permit_number", "")) > 40:
            raise HTTPException(400, "许可号码太长")
    if "tax_id" in out:
        out["tax_id"] = re.sub(r"[\s/]+", "", out["tax_id"])
        if not tax_id_ok(out["tax_id"]):
            raise HTTPException(400, "税号（Steuer-ID）是 11 位数字，这个号码不对：请对照税务局的信再核对")
    if "social_security_no" in out:
        out["social_security_no"] = re.sub(r"\s+", "", out["social_security_no"]).upper()
        if not re.fullmatch(r"\d{8}[A-Z]\d{3}", out["social_security_no"]):
            raise HTTPException(400, "社保号是 12 位（8 位数字 + 1 个字母 + 3 位数字），这个号码不对：请对照社保证再核对")
    if "health_insurance" in out and not (2 <= len(out["health_insurance"]) <= 50):
        raise HTTPException(400, "请填写医保公司的名字")
    if "iban" in out:
        out["iban"] = re.sub(r"\s+", "", out["iban"]).upper()
        if not iban_ok(out["iban"]):
            raise HTTPException(400, "IBAN 不对，请对照银行卡或网银再核对")
    if len(out.get("account_holder", "")) > 120:
        raise HTTPException(400, "户名太长")
    lacking = [FIELD_LABELS[name] for name, _kind, needed in spec["fields"] if needed and name not in out]
    if lacking and not (spec.get("lenient") and len((remark or "").strip()) >= 3):
        hint = "；没有这个号码的话，请在备注里说明" if spec.get("lenient") else ""
        raise HTTPException(400, f"还没填：{'、'.join(lacking)}{hint}")
    return out


FIELD_LABELS = {"birth_date": "出生日期", "address": "住址", "id_number": "证件号", "id_valid_until": "证件有效期",
                "permit_type": "许可类型", "permit_number": "许可号码", "permit_valid_until": "许可有效期",
                "tax_id": "税号", "tax_class": "税级", "social_security_no": "社保号", "health_insurance": "医保公司",
                "iban": "IBAN", "account_holder": "户名"}


def _on_roster(employee: Employee, code: str) -> bool:
    """Is everything this item asks for in the roster already? (Then it is not asked again.)"""
    spec = ITEMS[code]
    if not spec["fields"]:
        return False
    if code == "permit":
        return bool(employee.permit_type) and (employee.permit_type in NO_PERMIT_DATE or employee.permit_valid_until is not None)
    return all(getattr(employee, name, None) not in (None, "") for name, _kind, needed in spec["fields"] if needed)


# ── 1 清单 ───────────────────────────────────────────────────────────────────

def applies(employee: Optional[Employee]) -> bool:
    """Own employees: a supplier keeps the papers of its people itself."""
    return employee is not None and employee.status == "active" and (employee.source_type or "own") == "own"


def due_for(employee: Employee, today: date) -> date:
    earliest = today + timedelta(days=DUE_AT_LEAST)
    return max(earliest, employee.join_date - timedelta(days=DUE_BEFORE_START)) if employee.join_date else earliest


def open_case(db: Session, employee: Employee, actor: str, *, restart: bool = False) -> Optional[OnboardingCase]:
    """Open the case of a person (once), or start it again when HR asks for it. Returns None where it does not apply.
    Flushes; the caller commits."""
    if not applies(employee):
        return None
    today = business_date()
    case = db.scalar(select(OnboardingCase).where(OnboardingCase.employee_id == employee.id))
    if case is not None and not (restart and case.status not in OPEN):
        return case
    fresh = case is None
    if fresh:
        case = OnboardingCase(employee_id=employee.id, created_by=actor, due_date=due_for(employee, today), status="collecting")
        db.add(case)
        db.flush()
    else:
        case.due_date, case.completed_at, case.closed_reason = due_for(employee, today), None, None
        case.reminders_sent, case.hr_told_on, case.overdue_told_on = 0, None, None
    have = {row.code: row for row in _items(db, case)}
    for code in ITEMS:
        row = have.get(code)
        if row is None:
            row = OnboardingItem(case_id=case.id, code=code, required=required(code), status="pending")
            db.add(row)
        if row.status in ("pending", "returned") and _on_roster(employee, code):
            row.status, row.checked_at, row.checked_by, row.return_reason = "accepted", utcnow(), "花名册已有", None
    db.flush()
    rows = _items(db, case)
    case.status, case.last_reminder_on = stage(rows), today
    _touch(case)
    owed = missing(rows)
    _event(db, case, actor, "opened" if fresh else "reopened", f"要交 {len(owed)} 项，{case.due_date.isoformat()} 前")
    if not owed:
        case.completed_at = utcnow()
        _event(db, case, SYSTEM, "complete", "花名册里的资料已经齐了")
    else:
        told = _tell_person(db, employee, "invite", due=case.due_date.strftime("%d.%m."), rows=owed)
        if told:
            _event(db, case, SYSTEM, "invited", "已把清单发给本人")
        else:
            _event(db, case, SYSTEM, "no_login", "本人没有能用的登录账号：请驻仓经理或人事代交")
            _tell_hr(db, f"入职材料要代交：{_who(employee)}",
                     f"{_who(employee)} 没有能用的登录账号，自己交不了入职材料（{len(owed)} 项，{case.due_date.isoformat()} 前）。"
                     "请给他开账号，或由驻仓经理在「岗前准备」里代交、人事在「入职材料」里代填。")
        _tell_site(db, employee, f"新人的入职材料：{_who(employee)}（{len(owed)} 项，{case.due_date.isoformat()} 前）",
                   f"{_who(employee)} 的入职材料清单已发出：{_names('zh', owed)}。"
                   + ("本人可以在手机上交；本人不方便的，" if told else "本人没有登录账号，")
                   + "你可以在「岗前准备」里点「代交」替他录入和拍照。提交后的内容只有人事能看。")
    db.flush()
    return case


def open_on_hire(db: Session, employee: Employee, actor: str) -> Optional[OnboardingCase]:
    """For the places that create an employee: a problem here must never undo the hire. A record entered for someone
    who started long ago is not a hire — that person is not written to by the system on its own; HR starts the case by
    hand when the data is wanted (入职材料 › 发起材料收集)."""
    if employee.join_date is not None and employee.join_date < business_date() - HIRED_WITHIN:
        return None
    try:
        with db.begin_nested():
            return open_case(db, employee, actor)
    except Exception as exc:
        print(f"⚠ onboarding documents: case for employee {getattr(employee, 'id', '?')} not opened: {type(exc).__name__}")
        return None


# ── 2 提交 ───────────────────────────────────────────────────────────────────

def _open_item(db: Session, case: OnboardingCase, code: str) -> OnboardingItem:
    if code not in ITEMS:
        raise HTTPException(404, "没有这一项")
    if case.status == "cancelled":
        raise HTTPException(409, "这份入职材料已经取消")
    row = db.scalar(select(OnboardingItem).where(OnboardingItem.case_id == case.id, OnboardingItem.code == code).with_for_update())
    if row is None:
        raise HTTPException(404, "没有这一项")
    return row


def _files(db: Session, row: OnboardingItem) -> list[FileBlob]:
    return [blob for blob in (db.get(FileBlob, fid) for fid in _load(row.file_ids, [])) if blob is not None]


def _drop_files(db: Session, row: OnboardingItem) -> None:
    for blob in _files(db, row):
        db.delete(blob)
    row.file_ids = None


def add_file(db: Session, case: OnboardingCase, code: str, blob: FileBlob, actor: str) -> OnboardingItem:
    row = _open_item(db, case, code)
    if not ITEMS[code].get("files"):
        raise HTTPException(400, "这一项不需要上传文件")
    if row.status in DONE:
        raise HTTPException(409, "这一项已经办完，不能再改")
    if not blob.filename.lower().endswith(FILE_EXT):
        raise HTTPException(400, "请上传照片或 PDF")
    ids = _load(row.file_ids, [])
    if len(ids) >= MAX_FILES:
        raise HTTPException(400, f"每一项最多 {MAX_FILES} 个文件：请先删掉不要的")
    row.file_ids = json.dumps(ids + [blob.id])
    _touch(case)
    return row


def remove_file(db: Session, case: OnboardingCase, code: str, file_id: int) -> OnboardingItem:
    row = _open_item(db, case, code)
    ids = _load(row.file_ids, [])
    if file_id not in ids:
        raise HTTPException(404, "文件不存在")
    if row.status in DONE:
        raise HTTPException(409, "这一项已经办完，不能再改")
    blob = db.get(FileBlob, file_id)
    if blob is not None:
        db.delete(blob)
    row.file_ids = json.dumps([fid for fid in ids if fid != file_id]) if len(ids) > 1 else None
    _touch(case)
    return row


def item_file(db: Session, case: OnboardingCase, file_id: int) -> FileBlob:
    """A file that is still with the case (a filed one is read in the personnel file)."""
    for row in _items(db, case):
        if file_id in _load(row.file_ids, []):
            blob = db.get(FileBlob, file_id)
            if blob is not None:
                return blob
    raise HTTPException(404, "文件不存在")


def submit(db: Session, case: OnboardingCase, employee: Employee, code: str, values: dict, remark: Optional[str],
           actor: str, *, for_person: bool = False) -> OnboardingItem:
    """One item handed in — by the person, or for the person by the site manager or HR (for_person). It then waits for
    HR's check either way."""
    row = _open_item(db, case, code)
    if row.status in DONE:
        raise HTTPException(409, "这一项已经办完：要改请联系人事")
    if for_person and row.status == "submitted" and row.submitted_by != actor:
        raise HTTPException(409, "这一项已经有人交了，正在等人事核对：要改请联系人事")   # no overwriting unseen
    remark = (remark or "").strip()[:500] or None
    data = clean(code, values, remark)
    spec = ITEMS[code]
    has_files = bool(_load(row.file_ids, []))
    if not spec["fields"] and not has_files:
        raise HTTPException(400, "请先上传文件")
    if spec.get("files") == "permit" and data.get("permit_type") not in (None, "not_required") and not has_files \
            and not _permit_on_file(db, employee.id):
        raise HTTPException(400, "请上传许可的照片（正反面）")
    row.data, row.remark = (json.dumps(data, ensure_ascii=False) if data else None), remark
    row.status, row.submitted_at, row.submitted_by, row.return_reason = "submitted", utcnow(), actor, None
    db.flush()
    rows = _items(db, case)
    case.status = stage(rows)
    _touch(case)
    _event(db, case, actor, "handed_in" if for_person else "submitted", ITEMS[code]["label"])
    today = business_date()
    if case.hr_told_on != today:      # once a day per person, however many items come in
        case.hr_told_on = today
        left = len(missing(rows))
        _tell_hr(db, f"入职材料待核对：{_who(employee)}",
                 (f"{actor} 替 {_who(employee)} 交了入职材料" if for_person else f"{_who(employee)} 提交了入职材料")
                 + "，等人事核对。" + (f"还差 {left} 项没交。" if left else "要交的都交了。") + "到「入职材料」里办理。")
    return row


def _permit_on_file(db: Session, employee_id: int) -> Optional[EmployeeDocument]:
    return db.scalar(select(EmployeeDocument).where(
        EmployeeDocument.employee_id == employee_id, EmployeeDocument.category == "work_permit",
        EmployeeDocument.is_deleted.is_(False)).order_by(EmployeeDocument.created_at.desc()))


# ── 3 核对 ───────────────────────────────────────────────────────────────────

def accept(db: Session, case: OnboardingCase, employee: Employee, code: str, user: User, *, values: Optional[dict] = None,
           work_allowed: Optional[str] = None, restriction: Optional[str] = None) -> OnboardingItem:
    """HR has checked the item: the data goes into the roster, the files into the personnel file. ``values`` are HR's
    corrections, or the whole entry when HR does it for the person."""
    row = _open_item(db, case, code)
    if row.status in DONE:
        raise HTTPException(409, "这一项已经办完")
    spec, actor = ITEMS[code], user.display_name or user.username
    if row.status != "submitted" and values is None and spec["fields"]:
        raise HTTPException(409, "本人还没提交：代填的话请把内容一起填上")
    data = clean(code, {**_load(row.data, {}), **(values or {})})        # strict: a number may not be missing here
    blobs = _files(db, row)
    if not spec["fields"] and not blobs:
        raise HTTPException(400, "这一项还没有文件")
    permit_doc = None
    if code == "permit":
        if data["permit_type"] == "not_required":
            work_allowed = restriction = None
        else:
            work_allowed = work_allowed or "yes"
            if work_allowed not in PERMIT_WORK:
                raise HTTPException(400, "是否允许工作：请选 允许 / 有限制 / 不允许")
            if work_allowed == "restricted" and not (restriction or "").strip():
                raise HTTPException(400, "有限制时请写明许可上的附加条件")
            permit_doc = None if blobs else _permit_on_file(db, employee.id)
            if not blobs and permit_doc is None:
                raise HTTPException(400, "需要许可的复印件：请本人上传，或先在人事档案里上传工作许可文件")
    before = {}
    changes = {name: (date.fromisoformat(value) if kind == "date" else value)
               for name, kind, _needed in spec["fields"] for value in [data.get(name)] if value is not None}
    if code == "permit":
        changes.update(permit_work_allowed=work_allowed, permit_restriction=(restriction or "").strip()[:300] or None)
        if data["permit_type"] == "not_required":
            changes.update(permit_number=None, permit_valid_until=None)
    for name, value in changes.items():
        before[name] = getattr(employee, name)
        setattr(employee, name, value)
    from backend.routers.employees import _audit_changes
    _audit_changes(db, user, employee, before, "employee.onboarding_docs")
    valid_until = changes.get("id_valid_until") or changes.get("permit_valid_until")
    for index, blob in enumerate(blobs, 1):
        title = spec["label"] if spec["fields"] else blob.filename
        doc = EmployeeDocument(employee_id=employee.id, category=spec["category"], file_id=blob.id, source="upload",
                               title=(title + (f" {index}" if len(blobs) > 1 and spec["fields"] else ""))[:200],
                               valid_until=valid_until if code in ("identity", "permit") else None,
                               notes="入职材料：本人提交，人事核对通过", uploaded_by=row.submitted_by or actor)
        db.add(doc)
        permit_doc = permit_doc or (doc if code == "permit" else None)
    db.add(EmployeeEvent(employee_id=employee.id, event_type="document", event_date=business_date(),
                         title=f"入职材料核对通过：{spec['label']}", created_by=actor))
    row.status, row.checked_at, row.checked_by = "accepted", utcnow(), actor
    row.data = row.file_ids = row.return_reason = row.remark = None     # the roster and the file have it now
    db.flush()
    _event(db, case, actor, "accepted", spec["label"])
    _record_tasks(db, case, employee, actor, permit_doc)
    _settle(db, case, employee)
    return row


def send_back(db: Session, case: OnboardingCase, employee: Employee, code: str, reason: str, actor: str) -> OnboardingItem:
    row = _open_item(db, case, code)
    if row.status not in ("submitted", "not_applicable"):
        raise HTTPException(409, "只有等核对的或标了不适用的项目可以退回")
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise HTTPException(400, "请写明哪里不对，本人会看到这句话")
    row.status, row.return_reason, row.checked_at, row.checked_by = "returned", reason[:500], utcnow(), actor
    db.flush()
    _event(db, case, actor, "returned", f"{ITEMS[code]['label']}：{reason}")
    if _tell_person(db, employee, "returned", code=code, reason=reason[:300]):
        _event(db, case, SYSTEM, "told", f"已通知本人重新提交：{ITEMS[code]['label']}")
    _settle(db, case, employee)
    return row


def not_applicable(db: Session, case: OnboardingCase, employee: Employee, code: str, note: str, actor: str) -> OnboardingItem:
    row = _open_item(db, case, code)
    if row.status in DONE:
        raise HTTPException(409, "这一项已经办完")
    note = (note or "").strip()
    if len(note) < 3:
        raise HTTPException(400, "请写明为什么不适用")
    _drop_files(db, row)
    row.status, row.return_reason, row.data, row.checked_at, row.checked_by = "not_applicable", note[:500], None, utcnow(), actor
    db.flush()
    _event(db, case, actor, "not_applicable", f"{ITEMS[code]['label']}：{note}")
    _record_tasks(db, case, employee, actor, None)
    _settle(db, case, employee)
    return row


def _record_tasks(db: Session, case: OnboardingCase, employee: Employee, actor: str, permit_doc) -> None:
    """HR accepting these items is the check the onboarding task stands for: record it where 岗前准备 reads it."""
    state = {row.code: row.status for row in _items(db, case)}
    for task_code, codes in TASK_OF.items():
        if not all(state.get(code) in DONE for code in codes):
            continue
        task = db.scalar(select(EmployeeOnboardingTask).where(EmployeeOnboardingTask.employee_id == employee.id,
                                                              EmployeeOnboardingTask.task_code == task_code))
        if task is None or task.status != "pending":
            continue
        task.status, task.completed_at, task.completed_by = "completed", utcnow(), actor
        task.notes = "入职材料逐项核对通过（自动记录）"
        if task_code == "work_authorization" and permit_doc is not None:
            db.flush()
            task.document_id = permit_doc.id
        _event(db, case, SYSTEM, "task_done", f"入职任务已记为完成：{task.title}")


def _settle(db: Session, case: OnboardingCase, employee: Employee) -> None:
    """The stage after a change; on the step to complete the person is told and the case closes."""
    was, now = case.status, stage(_items(db, case))
    case.status = now
    _touch(case)
    if now == "complete" and was != "complete":
        case.completed_at = utcnow()
        _event(db, case, SYSTEM, "complete", "要交的都核对通过了")
        _tell_person(db, employee, "complete")
    elif now != "complete":
        case.completed_at = None


def cancel(db: Session, case: OnboardingCase, actor: str, reason: str) -> None:
    """Nothing that was not checked is kept."""
    if case.status == "cancelled":
        return
    for row in _items(db, case):
        if row.status not in DONE:
            _drop_files(db, row)
            row.status, row.data, row.remark, row.submitted_at, row.submitted_by = "pending", None, None, None, None
    case.status, case.closed_reason = "cancelled", (reason or "").strip()[:300] or None
    _touch(case)
    _event(db, case, actor, "cancelled", reason)


# ── 4 跟进 ───────────────────────────────────────────────────────────────────

def close_when_gone(db: Session, employee: Optional[Employee], actor: str = SYSTEM) -> bool:
    """The person has left, was set inactive or became a supplier's employee: the open case ends now. Called where the
    employment ends (services/terminations.end_employment) and before HR's list is read, so that nobody is asked to
    hand in papers for someone who is gone until the hourly step comes round (patrol 2026-11-20)."""
    if employee is None or applies(employee):
        return False
    case = db.scalar(select(OnboardingCase).where(OnboardingCase.employee_id == employee.id, OnboardingCase.status.in_(OPEN)))
    if case is None:
        return False
    cancel(db, case, actor, "已离职、停用或转为供应商员工")
    return True


def reminder_days(case: OnboardingCase) -> list[date]:
    return ([case.due_date - timedelta(days=n) for n in REMIND_BEFORE]
            + [case.due_date + timedelta(days=REMIND_AFTER_EVERY * n) for n in range(1, REMIND_AFTER_TIMES + 1)])


def next_reminder(case: OnboardingCase, today: date) -> Optional[date]:
    """The next day the person is written to (None: the schedule is through)."""
    last = case.last_reminder_on or case.created_at.date()
    due_now = [day for day in reminder_days(case) if last < day <= today]
    if due_now:
        return today
    later = [day for day in reminder_days(case) if day > today]
    return later[0] if later else None


def remind(db: Session, case: OnboardingCase, employee: Employee, today: date, actor: str = SYSTEM) -> bool:
    owed = missing(_items(db, case))
    if not owed:
        return False
    late = (today - case.due_date).days
    sent = (_tell_person(db, employee, "late", days=late, rows=owed) if late > 0
            else _tell_person(db, employee, "remind", due=case.due_date.strftime("%d.%m."), rows=owed))
    if not sent:
        return False
    case.reminders_sent, case.last_reminder_on = (case.reminders_sent or 0) + 1, today
    _touch(case)
    _event(db, case, actor, "reminded", f"第 {case.reminders_sent} 次提醒本人，还差 {len(owed)} 项")
    return True


def follow_up(db: Session, today: Optional[date] = None, hour: Optional[int] = None) -> int:
    """The hourly step (services/terminations._run_due_jobs): at most one message of each kind per case and day."""
    local = datetime.now(ZoneInfo("Europe/Berlin"))
    today, hour = today or local.date(), local.hour if hour is None else hour
    done = 0
    cases = db.scalars(select(OnboardingCase).where(OnboardingCase.status.in_(OPEN))).all()
    for case in cases:   # closing a case writes to nobody: at any hour
        if not applies(db.get(Employee, case.employee_id)):
            cancel(db, case, SYSTEM, "已离职、停用或转为供应商员工")
            done += 1
    if hour < QUIET_BEFORE_HOUR:
        return done
    for case in cases:
        if case.status not in OPEN:
            continue
        employee = db.get(Employee, case.employee_id)
        rows = _items(db, case)
        owed, checks = missing(rows), waiting(rows)
        if owed and next_reminder(case, today) == today and remind(db, case, employee, today):
            done += 1
        oldest = min((row.submitted_at for row in checks if row.submitted_at), default=None)
        if oldest is not None and utcnow() - oldest >= HR_CHECK_AFTER and case.hr_told_on != today:
            case.hr_told_on = today
            _tell_hr(db, f"入职材料等核对已超过 2 天：{_who(employee)}",
                     f"{_who(employee)} 有 {len(checks)} 项入职材料等人事核对。到「入职材料」里办理。")
            _event(db, case, SYSTEM, "hr_reminded", f"{len(checks)} 项等核对超过 2 天，已提醒人事")
            _touch(case)
            done += 1
        late = today > case.due_date
        eve = employee.join_date is not None and employee.join_date - timedelta(days=1) == today
        if owed and (late or eve) and (case.overdue_told_on is None or (eve and case.overdue_told_on != today)):
            case.overdue_told_on = today
            when = "明天入职" if eve else f"已过期 {(today - case.due_date).days} 天"
            _tell_hr(db, f"入职材料没交齐（{when}）：{_who(employee)}",
                     f"{_who(employee)} 的入职材料还差 {len(owed)} 项：{_names('zh', owed)}。"
                     f"截止日 {case.due_date.isoformat()}，已提醒本人 {case.reminders_sent or 0} 次。"
                     "请联系本人，或在「入职材料」里代为录入。", urgent=True, site_of=employee)
            _event(db, case, SYSTEM, "escalated", f"{when}，还差 {len(owed)} 项：已告知人事和驻仓经理")
            _touch(case)
            done += 1
    if done:
        db.commit()
    return done


# ── what the pages read ─────────────────────────────────────────────────────

def _file_views(db: Session, row: OnboardingItem) -> list[dict]:
    return [{"id": blob.id, "name": blob.filename, "content_type": blob.content_type, "size": blob.size} for blob in _files(db, row)]


def item_view(db: Session, row: OnboardingItem, *, values: bool) -> dict:
    spec = ITEMS[row.code]
    return {"code": row.code, "label": spec["label"], "required": bool(row.required), "status": row.status,
            "fields": [{"name": name, "label": FIELD_LABELS[name], "kind": kind, "required": needed,
                        "options": list(CHOICES.get(name, ()))} for name, kind, needed in spec["fields"]],
            "files_mode": spec.get("files"), "lenient": bool(spec.get("lenient")), "max_files": MAX_FILES,
            "values": _load(row.data, {}) if values else None, "files": _file_views(db, row) if values else None,
            "file_count": len(_load(row.file_ids, [])), "remark": row.remark if values else None,
            "return_reason": row.return_reason,
            "submitted_at": row.submitted_at.isoformat() + "Z" if row.submitted_at else None, "submitted_by": row.submitted_by,
            "checked_at": row.checked_at.isoformat() + "Z" if row.checked_at else None, "checked_by": row.checked_by}


def progress(rows: list[OnboardingItem]) -> dict:
    needed = [row for row in rows if row.required]
    return {"required": len(needed), "done": sum(row.status in DONE for row in needed),
            "handed_in": sum(row.status in DONE or row.status == "submitted" for row in needed),
            "missing": len(missing(rows)), "waiting": len(waiting(rows)),
            "returned": sum(row.status == "returned" for row in rows)}


def case_view(db: Session, case: OnboardingCase, employee: Employee, today: Optional[date] = None) -> dict:
    """The row of the list: where the person is and what happens next (no values)."""
    today = today or business_date()
    rows = _items(db, case)
    late = max(0, (today - case.due_date).days) if case.status in OPEN and missing(rows) else 0
    upcoming = next_reminder(case, today) if case.status in OPEN and missing(rows) else None
    return {"id": case.id, "employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no,
            "warehouse": employee.primary_warehouse, "position": employee.position,
            "join_date": employee.join_date.isoformat() if employee.join_date else None,
            "status": case.status, "version": case.version, "due_date": case.due_date.isoformat(), "overdue_days": late,
            "progress": progress(rows), "reminders_sent": case.reminders_sent or 0,
            "next_reminder": upcoming.isoformat() if upcoming else None,
            "has_login": account_of(db, employee) is not None,
            "created_at": case.created_at.isoformat() + "Z",
            "completed_at": case.completed_at.isoformat() + "Z" if case.completed_at else None,
            "closed_reason": case.closed_reason,
            "items": [{"code": row.code, "label": ITEMS[row.code]["label"], "status": row.status, "required": bool(row.required)}
                      for row in rows]}


def detail_view(db: Session, case: OnboardingCase, employee: Employee) -> dict:
    events = db.scalars(select(OnboardingEvent).where(OnboardingEvent.case_id == case.id)
                        .order_by(OnboardingEvent.at.desc(), OnboardingEvent.id.desc()).limit(200)).all()
    return {**case_view(db, case, employee),
            "items": [item_view(db, row, values=True) for row in _items(db, case)],
            "permit_on_file": _permit_on_file(db, employee.id) is not None,
            "events": [{"at": e.at.isoformat() + "Z", "actor": e.actor, "kind": e.kind, "detail": e.detail} for e in events]}


def mine_view(db: Session, employee: Employee) -> dict:
    """What the person sees: their own entries until HR has taken them over."""
    case = db.scalar(select(OnboardingCase).where(OnboardingCase.employee_id == employee.id))
    if case is None or case.status == "cancelled":
        return {"case": None, "items": []}
    rows, today = _items(db, case), business_date()
    return {"case": {"status": case.status, "due_date": case.due_date.isoformat(), "progress": progress(rows),
                     "overdue_days": max(0, (today - case.due_date).days) if missing(rows) else 0,
                     "join_date": employee.join_date.isoformat() if employee.join_date else None},
            "items": [item_view(db, row, values=row.status not in DONE) for row in rows]}


def site_view(db: Session, case: OnboardingCase, employee: Employee, actor: Optional[str] = None) -> dict:
    """For the one who hands in for the person: the list with each item's state, the file names of what is still with
    the case (to take one back), HR's note on a returned item — and no value and no file content. "mine": this
    reader handed the waiting item in and may still correct it; what somebody else handed in is HR's to send back."""
    rows, today = _items(db, case), business_date()
    items = []
    for row in rows:
        view = item_view(db, row, values=False)
        view["files"] = ([{"id": blob.id, "name": blob.filename} for blob in _files(db, row)] if row.status not in DONE else [])
        view["mine"] = row.status == "submitted" and actor is not None and row.submitted_by == actor
        items.append(view)
    return {"case": {"status": case.status, "due_date": case.due_date.isoformat(), "progress": progress(rows),
                     "overdue_days": max(0, (today - case.due_date).days) if missing(rows) else 0,
                     "join_date": employee.join_date.isoformat() if employee.join_date else None},
            "employee": {"id": employee.id, "name": employee.name, "emp_no": employee.emp_no}, "items": items}


def site_progress(db: Session, employee_ids: list[int]) -> dict[int, dict]:
    """For 岗前准备: how far each person is — counts and stage only, also for a site manager."""
    if not employee_ids:
        return {}
    out, today = {}, business_date()
    for case in db.scalars(select(OnboardingCase).where(OnboardingCase.employee_id.in_(employee_ids))).all():
        rows = _items(db, case)
        out[case.employee_id] = {"status": case.status, "due_date": case.due_date.isoformat(), **progress(rows),
                                 "can_hand_in": case.status in OPEN and bool(missing(rows)),
                                 "overdue_days": max(0, (today - case.due_date).days) if case.status in OPEN and missing(rows) else 0}
    return out
