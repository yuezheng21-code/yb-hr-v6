"""派遣通知 (owner, 2026-12-27: 「让系统在每次派遣前自动给员工发客户名称和地址」).

§ 11 Abs. 2 AÜG, from 1.1.2027 Abs. 2a (BGBl. 2026 I Nr. 411): before every Überlassung the lender tells the worker in
Textform (1) that they work as an agency worker and (2) the company name and address of the hirer; a breach costs up to
2,000 € each time (§ 16 AÜG). Two kinds of Überlassung stand in the system:

  · a placement (work_assignments) on an AÜG package — the hirer is the customer;
  · a nomination under an intra-group leasing contract — the hirer is the borrowing group company.

The notice goes out as soon as the placement is saved, and an hourly job catches up (an address filled in later, an
account created later, the program was off). It goes out again when the hirer, its address, the site or the start changes, and
a cancelled placement is called off. The German text counts; people who use the app in another language get a translation
above it. Without a complete address or a login account nothing can be sent: the HR agent says so (services/statutory.py),
and HR hands the printed notice over and records it here. Supplier staff are told by their own employer."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.hr_management import AssignmentNotice
from backend.models.message import MessageRead, SystemMessage

SENDER = "派遣通知"
NO_ADDRESS, NO_ACCOUNT = "no_address", "no_account"

TEXT = {
    "de": {
        "subject": "Einsatzmitteilung: {hirer}, ab {start}",
        "intro": "Guten Tag {name},\n\nfür den folgenden Einsatz werden Sie als Leiharbeitnehmerin oder Leiharbeitnehmer tätig.",
        "hirer": "Entleiher (Firma)", "address": "Anschrift", "site": "Einsatzort", "start": "Beginn", "end": "Voraussichtliches Ende",
        "open": "offen",
        "stay": "Ihr Arbeitgeber bleibt {employer}.", "ask": "Bei Fragen wenden Sie sich bitte an die Personalabteilung.",
        "replaces": "Diese Mitteilung ersetzt die Mitteilung vom {date}.",
        "off_subject": "Einsatz entfällt: {hirer}, {start}",
        "off": "Guten Tag {name},\n\nder angekündigte Einsatz bei {hirer} ab {start} entfällt. Ihr Arbeitsverhältnis bleibt davon unberührt. Bitte warten Sie auf eine neue Mitteilung.",
    },
    "zh": {
        "subject": "派遣通知：{start} 起去 {hirer}",
        "intro": "{name}，你好：\n\n下面这次派驻，你是作为派遣员工（Leiharbeitnehmer）工作。",
        "hirer": "用工单位（客户公司）", "address": "地址", "site": "工作地点", "start": "开始", "end": "预计结束", "open": "未定",
        "stay": "你的雇主不变，仍是 {employer}。", "ask": "有问题请找人事。",
        "replaces": "这份通知代替 {date} 的通知。",
        "off_subject": "派遣取消：{hirer}，{start}",
        "off": "{name}，你好：\n\n原定 {start} 起去 {hirer} 的派驻取消了。你的劳动合同不受影响，请等新的通知。",
    },
    "en": {
        "subject": "Assignment notice: {hirer}, from {start}",
        "intro": "Hello {name},\n\nfor the following assignment you will work as an agency worker (Leiharbeitnehmer).",
        "hirer": "Hirer (company)", "address": "Address", "site": "Place of work", "start": "Start", "end": "Expected end", "open": "open",
        "stay": "Your employer is still {employer}.", "ask": "If you have questions, please contact HR.",
        "replaces": "This notice replaces the notice of {date}.",
        "off_subject": "Assignment cancelled: {hirer}, {start}",
        "off": "Hello {name},\n\nthe planned assignment at {hirer} from {start} is cancelled. Your employment contract is not affected. Please wait for a new notice.",
    },
    "ar": {
        "subject": "إشعار تكليف: {hirer} اعتبارًا من {start}",
        "intro": "مرحبًا {name}،\n\nفي التكليف التالي ستعمل بصفتك عاملًا مُعارًا (Leiharbeitnehmer).",
        "hirer": "الشركة المستفيدة (العميل)", "address": "العنوان", "site": "مكان العمل", "start": "البداية", "end": "النهاية المتوقعة",
        "open": "غير محددة",
        "stay": "يبقى صاحب عملك {employer}.", "ask": "للاستفسار يرجى التواصل مع قسم الموارد البشرية.",
        "replaces": "يحل هذا الإشعار محل الإشعار المؤرخ {date}.",
        "off_subject": "أُلغي التكليف: {hirer}، {start}",
        "off": "مرحبًا {name}،\n\nأُلغي التكليف المقرر لدى {hirer} اعتبارًا من {start}. لا يتأثر عقد عملك بذلك. يرجى انتظار إشعار جديد.",
    },
    "tr": {
        "subject": "Görevlendirme bildirimi: {hirer}, {start} tarihinden itibaren",
        "intro": "Merhaba {name},\n\naşağıdaki görevde ödünç işçi (Leiharbeitnehmer) olarak çalışacaksınız.",
        "hirer": "Çalışacağınız firma (Entleiher)", "address": "Adres", "site": "Çalışma yeri", "start": "Başlangıç", "end": "Tahmini bitiş",
        "open": "belirsiz",
        "stay": "İşvereniniz {employer} olarak kalır.", "ask": "Sorularınız için lütfen personel bölümüne başvurun.",
        "replaces": "Bu bildirim, {date} tarihli bildirimin yerine geçer.",
        "off_subject": "Görev iptal edildi: {hirer}, {start}",
        "off": "Merhaba {name},\n\n{start} tarihinde {hirer} firmasında başlaması planlanan görev iptal edildi. İş sözleşmeniz bundan etkilenmez. Lütfen yeni bir bildirim bekleyin.",
    },
    "pl": {
        "subject": "Informacja o skierowaniu: {hirer}, od {start}",
        "intro": "Dzień dobry {name},\n\nw ramach poniższego skierowania będzie Pan/Pani pracować jako pracownik tymczasowy (Leiharbeitnehmer).",
        "hirer": "Pracodawca użytkownik (firma)", "address": "Adres", "site": "Miejsce pracy", "start": "Początek", "end": "Przewidywany koniec",
        "open": "nieokreślony",
        "stay": "Pana/Pani pracodawcą pozostaje {employer}.", "ask": "W razie pytań prosimy o kontakt z działem kadr.",
        "replaces": "Ta informacja zastępuje informację z dnia {date}.",
        "off_subject": "Skierowanie odwołane: {hirer}, {start}",
        "off": "Dzień dobry {name},\n\nzapowiedziane skierowanie do firmy {hirer} od {start} zostaje odwołane. Umowa o pracę pozostaje bez zmian. Prosimy czekać na nową informację.",
    },
    "hu": {
        "subject": "Kirendelési értesítés: {hirer}, kezdés: {start}",
        "intro": "Tisztelt {name}!\n\nAz alábbi kirendelés során Ön kölcsönzött munkavállalóként (Leiharbeitnehmer) dolgozik.",
        "hirer": "Kölcsönvevő cég", "address": "Cím", "site": "Munkavégzés helye", "start": "Kezdés", "end": "Várható befejezés",
        "open": "nincs meghatározva",
        "stay": "Az Ön munkáltatója továbbra is: {employer}.", "ask": "Kérdés esetén forduljon a személyzeti osztályhoz.",
        "replaces": "Ez az értesítés a(z) {date} napi értesítés helyébe lép.",
        "off_subject": "Kirendelés törölve: {hirer}, {start}",
        "off": "Tisztelt {name}!\n\nA bejelentett kirendelés ({hirer}, kezdés: {start}) elmarad. A munkaszerződését ez nem érinti. Kérjük, várja meg az új értesítést.",
    },
    "vi": {
        "subject": "Thông báo cử đi làm việc: {hirer}, từ {start}",
        "intro": "Xin chào {name},\n\ntrong lần cử đi làm việc dưới đây, anh/chị làm việc với tư cách lao động cho thuê lại (Leiharbeitnehmer).",
        "hirer": "Công ty tiếp nhận", "address": "Địa chỉ", "site": "Nơi làm việc", "start": "Bắt đầu", "end": "Dự kiến kết thúc",
        "open": "chưa xác định",
        "stay": "Công ty tuyển dụng của anh/chị vẫn là {employer}.", "ask": "Nếu có thắc mắc, vui lòng liên hệ phòng nhân sự.",
        "replaces": "Thông báo này thay thế thông báo ngày {date}.",
        "off_subject": "Hủy cử đi làm việc: {hirer}, {start}",
        "off": "Xin chào {name},\n\nviệc cử đi làm việc tại {hirer} từ {start} đã bị hủy. Hợp đồng lao động của anh/chị không bị ảnh hưởng. Vui lòng chờ thông báo mới.",
    },
}
DIVIDER = "— Deutsch (maßgebliche Fassung) —"


@dataclass
class Placement:
    source: str                  # assignment / nomination
    source_id: int
    employee: Employee
    hirer_ref: str
    hirer: str
    address: str                 # "" = none or not complete
    site: str
    start: date
    end: Optional[date]

    @property
    def key(self) -> tuple[str, int, int]:
        return self.source, self.source_id, self.employee.id


def _line(value: Optional[str]) -> str:
    return ", ".join(part.strip(" ,") for part in str(value or "").splitlines() if part.strip(" ,"))


def _address(value: Optional[str]) -> str:
    """The address on one line, "" when it cannot be one (no house number and no postcode in it)."""
    line = _line(value)
    return line if any(ch.isdigit() for ch in line) else ""


def _d(value: Optional[date]) -> str:
    return value.strftime("%d.%m.%Y") if value else ""


def placements(db: Session, today: date) -> list[Placement]:
    """Every Überlassung of an own active employee that runs or is planned."""
    from backend.models.domain import (CustomerContract, IntraGroupLeasingAgreement, IntraGroupLeasingNomination,
                                       WorkAssignment, WorkPackage)
    from backend.models.finance import Customer
    from backend.models.group import LegalEntity
    from backend.models.warehouse import Warehouse
    own = (Employee.status == "active", or_(Employee.source_type.is_(None), Employee.source_type == "own"))
    out = []
    rows = db.execute(
        select(WorkAssignment, Employee, Customer, Warehouse)
        .join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
        .join(Employee, Employee.id == WorkAssignment.employee_id)
        .join(Customer, Customer.id == WorkPackage.customer_id)
        .outerjoin(CustomerContract, CustomerContract.id == WorkPackage.customer_contract_id)
        .outerjoin(Warehouse, Warehouse.code == WorkPackage.warehouse_code)
        .where(*own, WorkAssignment.employer_type == "our_company", WorkAssignment.status.in_(("planned", "active")),
               or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= today),
               WorkPackage.status != "cancelled",
               or_(WorkPackage.delivery_model == "aueg", CustomerContract.delivery_model == "aueg"))
        .order_by(WorkAssignment.id)).all()
    for a, person, customer, warehouse in rows:
        name, form = customer.name.strip(), (customer.legal_form or "").strip()
        if form and form.casefold() not in name.casefold():
            name = f"{name} ({form})"
        site = ", ".join(part for part in ((warehouse.name if warehouse else a.warehouse_code) or "",
                                           _line(warehouse.address) if warehouse else "") if part)
        out.append(Placement("assignment", a.id, person, f"customer:{customer.id}", name[:300], _address(customer.address)[:500],
                             site[:400], a.effective_from, a.effective_until))
    for n, person, borrower in db.execute(
            select(IntraGroupLeasingNomination, Employee, LegalEntity)
            .join(IntraGroupLeasingAgreement, IntraGroupLeasingAgreement.id == IntraGroupLeasingNomination.agreement_id)
            .join(Employee, Employee.id == IntraGroupLeasingNomination.employee_id)
            .join(LegalEntity, LegalEntity.id == IntraGroupLeasingAgreement.borrower_entity_id)
            .where(*own, IntraGroupLeasingNomination.status == "active", IntraGroupLeasingAgreement.status == "active",
                   or_(IntraGroupLeasingNomination.valid_until.is_(None), IntraGroupLeasingNomination.valid_until >= today))
            .order_by(IntraGroupLeasingNomination.id)).all():
        out.append(Placement("nomination", n.id, person, f"entity:{borrower.id}", borrower.name[:300], _address(borrower.address)[:500],
                             "", n.valid_from, n.valid_until))
    return out


def _latest(db: Session) -> dict[tuple[str, int, int], AssignmentNotice]:
    """The last notice per placement and person."""
    return {(n.source, n.source_id, n.employee_id): n for n in db.scalars(select(AssignmentNotice).order_by(AssignmentNotice.id))}


def _due(p: Placement, last: Optional[AssignmentNotice], today: date) -> bool:
    if last is None or last.kind == "cancelled":
        return True
    if (last.hirer_name, last.hirer_address, last.site or "") != (p.hirer, p.address or last.hirer_address, p.site):
        return True
    return last.starts_on != p.start and p.start >= today


def account_of(db: Session, employee: Employee):
    from backend.models.user import User
    account = db.get(User, employee.user_id) if employee.user_id else None
    return account if account is not None and account.is_active else None


def _obstacle(db: Session, p: Placement) -> Optional[str]:
    return NO_ADDRESS if not p.address else NO_ACCOUNT if account_of(db, p.employee) is None else None


def due(db: Session, today: date) -> list[tuple[Placement, Optional[AssignmentNotice], Optional[str]]]:
    """(placement, the last notice, what is in the way) for everybody who has not been told what is true now."""
    latest = _latest(db)
    out = []
    for p in placements(db, today):
        last = latest.get(p.key)
        if _due(p, last, today):
            out.append((p, last, _obstacle(db, p)))
    return out


def _company(db: Session, employee: Employee, day: date) -> dict:
    """The employer's name, address and register entry; {} when no contract says who it is — a notice never guesses."""
    from backend.services.contract_coverage import employer_on
    from backend.services.group import company_for
    entity = employer_on(db, employee.id, day)
    return company_for(db, entity) if entity else {}


def _employer(db: Session, employee: Employee, day: date) -> str:
    return str(_company(db, employee, day).get("company_name") or "")


def _signed(text: str, employer: str) -> str:
    """The German text with its last lines: who sends it and why."""
    return f"{text}\n\n" + (f"{employer}\n" if employer else "") + "Mitteilung vor der Überlassung nach § 11 AÜG"


def _block(lang: str, p: Placement, employer: str, last: Optional[AssignmentNotice]) -> str:
    t = TEXT[lang]
    lines = [f"{t['hirer']}: {p.hirer}", f"{t['address']}: {p.address}"]
    if p.site:
        lines.append(f"{t['site']}: {p.site}")
    lines += [f"{t['start']}: {_d(p.start)}", f"{t['end']}: {_d(p.end) or t['open']}"]
    parts = [t["intro"].format(name=p.employee.name)]
    if last is not None and last.kind == "notice":
        parts.append(t["replaces"].format(date=_d(last.given_on)))
    parts += ["\n".join(lines), " ".join(([t["stay"].format(employer=employer)] if employer else []) + [t["ask"]])]
    return _signed("\n\n".join(parts), employer) if lang == "de" else "\n\n".join(parts)


def _language(lang: Optional[str]) -> str:
    code = str(lang or "zh").lower().replace("_", "-").split("-")[0]
    return code if code in TEXT else "en"


def german(db: Session, p: Placement, last: Optional[AssignmentNotice] = None) -> str:
    return _block("de", p, _employer(db, p.employee, p.start), last)


def _add(db: Session, p: Placement, last: Optional[AssignmentNotice], *, kind: str, channel: str, text: str, given_on: date,
         actor: str, message_id: Optional[int] = None) -> AssignmentNotice:
    row = AssignmentNotice(source=p.source, source_id=p.source_id, employee_id=p.employee.id,
                           chain=f"{p.source}:{p.source_id}:{p.employee.id}:{last.id if last else 0}", kind=kind, channel=channel,
                           hirer_ref=p.hirer_ref, hirer_name=p.hirer, hirer_address=p.address, site=p.site or None, starts_on=p.start,
                           ends_on=p.end, text=text, message_id=message_id, given_on=given_on, created_by=actor[:100])
    db.add(row)
    db.flush()
    return row


def _message(db: Session, username: str, subject: str, body: str) -> int:
    msg = SystemMessage(sender="system", sender_display=SENDER, recipient=username, subject=subject[:200], body=body,
                        msg_type="notice", priority="high")
    db.add(msg)
    db.flush()
    return msg.id


def _send(db: Session, p: Placement, last: Optional[AssignmentNotice], today: date) -> None:
    account = account_of(db, p.employee)
    lang, employer = _language(account.lang), _employer(db, p.employee, p.start)
    text = _block("de", p, employer, last)
    if lang != "de":
        text = f"{_block(lang, p, employer, last)}\n\n{DIVIDER}\n\n{text}"
    subject = TEXT[lang]["subject"].format(hirer=p.hirer, start=_d(p.start))
    _add(db, p, last, kind="notice", channel="app", text=text, given_on=today, actor="system",
         message_id=_message(db, account.username, subject, text))


def _call_off(db: Session, today: date, latest: dict, standing: dict) -> int:
    """Tell people whose announced placement will not start after all (cancelled, given to somebody else, another customer)."""
    from backend.models.domain import IntraGroupLeasingNomination, WorkAssignment, WorkPackage
    n = 0
    for key, last in latest.items():
        if last.kind != "notice" or last.starts_on <= today or key in standing:
            continue
        source, source_id, employee_id = key
        row = db.get(WorkAssignment if source == "assignment" else IntraGroupLeasingNomination, source_id)
        if row is not None and row.employee_id == employee_id and row.status in ("planned", "active"):
            if source == "nomination":
                continue
            package = db.get(WorkPackage, row.work_package_id)
            if package is not None and f"customer:{package.customer_id}" == last.hirer_ref:
                continue            # the same customer, only no longer as agency work: the person still goes there
        person = db.get(Employee, employee_id)
        account = account_of(db, person) if person is not None and person.status == "active" else None
        if account is None:
            continue
        lang, employer = _language(account.lang), _employer(db, person, last.starts_on)
        fill = {"name": person.name, "hirer": last.hirer_name, "start": _d(last.starts_on)}
        text = _signed(TEXT["de"]["off"].format(**fill), employer)
        if lang != "de":
            text = f"{TEXT[lang]['off'].format(**fill)}\n\n{DIVIDER}\n\n{text}"
        gone = Placement(source, source_id, person, last.hirer_ref, last.hirer_name, last.hirer_address, last.site or "",
                         last.starts_on, last.ends_on)
        try:
            with db.begin_nested():
                _add(db, gone, last, kind="cancelled", channel="app", text=text, given_on=today, actor="system",
                     message_id=_message(db, account.username, TEXT[lang]["off_subject"].format(**fill), text))
            n += 1
        except IntegrityError:
            pass                    # told by another process in the same moment
    return n


def send_due(db: Session, today: Optional[date] = None) -> int:
    """Send what is due and can be sent; the hourly HR job, and after a placement or nomination was saved. Commits."""
    from backend.services.access import business_date
    today = today or business_date()
    n = 0
    for p, last, obstacle in due(db, today):
        if obstacle:
            continue
        try:
            with db.begin_nested():
                _send(db, p, last, today)
            n += 1
        except IntegrityError:
            pass                    # sent by another process in the same moment
    standing = {p.key: p for p in placements(db, today)}
    n += _call_off(db, today, _latest(db), standing)
    db.commit()
    return n


def find(db: Session, source: str, source_id: int, today: date) -> Optional[Placement]:
    return next((p for p in placements(db, today) if (p.source, p.source_id) == (source, source_id)), None)


def record_paper(db: Session, p: Placement, given_on: date, actor: str, today: date) -> AssignmentNotice:
    """HR handed the printed notice over. Raises ValueError with the reason when that cannot be. Does not commit."""
    if not p.address:
        raise ValueError(f"{p.hirer} 还没有完整的地址：先补上地址，再打印交给本人")
    if not today - timedelta(days=365) <= given_on <= today:
        raise ValueError("交给本人的日期只能是今天或最近一年内的日子")
    last = _latest(db).get(p.key)
    return _add(db, p, last, kind="notice", channel="paper", text=german(db, p, last), given_on=given_on, actor=actor)


def _state(db: Session, p: Placement, last: Optional[AssignmentNotice], today: date) -> str:
    """sent / paper, or what is in the way: no_address / no_account; waiting = goes out with the next round."""
    if not _due(p, last, today):
        return "paper" if last.channel == "paper" else "sent"
    return _obstacle(db, p) or "waiting"


def after_saving(db: Session, source: str, source_id: int, today: date) -> Optional[str]:
    """A placement or nomination was saved: tell the person now. Returns the state for the page (None: no Überlassung of an
    own employee). Never fails the saving — what does not work now, the hourly job does."""
    try:
        send_due(db, today)
        p = find(db, source, source_id, today)
        return _state(db, p, _latest(db).get(p.key), today) if p is not None else None
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print(f"⚠ assignment notice after saving {source} {source_id}: {type(exc).__name__}: {exc}")
        return None


def overview(db: Session, today: date, employee_ids: Optional[set[int]] = None) -> list[dict]:
    """Every running or planned Überlassung with what the person was told and when, those not told first."""
    latest = _latest(db)
    out = []
    for p in placements(db, today):
        if employee_ids is not None and p.employee.id not in employee_ids:
            continue
        last = latest.get(p.key)
        missing = _due(p, last, today)
        read = db.scalar(select(MessageRead.read_at).where(MessageRead.message_id == last.message_id)
                         .order_by(MessageRead.id).limit(1)) if last is not None and last.message_id else None
        out.append({
            "source": p.source, "source_id": p.source_id, "employee_id": p.employee.id, "employee_name": p.employee.name,
            "emp_no": p.employee.emp_no, "hirer": p.hirer, "address": p.address, "site": p.site, "start": p.start.isoformat(),
            "end": p.end.isoformat() if p.end else None,
            "state": _state(db, p, last, today),
            "given_on": last.given_on.isoformat() if last is not None and last.kind == "notice" else None,
            "read_at": read.isoformat() + "Z" if read else None,
            "late": bool(last is not None and last.kind == "notice" and last.given_on > p.start) or (missing and p.start <= today)})
    out.sort(key=lambda r: (r["state"] in ("sent", "paper"), r["start"], r["employee_name"]))
    return out


def letter(db: Session, p: Placement) -> bytes:
    """The notice as a printed letter (German) with a line for the receipt."""
    from backend.services.doc_render import to_pdf
    company = _company(db, p.employee, p.start)
    text = ("# Einsatzmitteilung vor der Überlassung\n\n" + german(db, p) +
            "\n\n\nErhalten am: ____________________     Unterschrift: ______________________________")
    return to_pdf(text, f"Einsatzmitteilung – {p.employee.name}", letterhead={
        "name": company.get("company_name"), "address": company.get("company_address"),
        "register": company.get("company_register")} if company else None)
