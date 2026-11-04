"""Berufsausbildung (apprentices): statutory checks on the contract and the computed per-apprentice checklist.

Contract type "ausbildung" = an EmployeeContract with the training_* columns. Enforced on create / amend (HTTP 422):
  · § 20 BBiG         probation at least 1, at most 4 months
  · § 21 Abs. 1 BBiG  end date = start + training period (± 7 days; an IHK-approved shorter period → enter those months)
  · § 17 BBiG         an allowance for every training year, rising every year (Abs. 1), each ≥ the statutory minimum
                      (Mindestausbildungsvergütung, Abs. 2) of the year training began — setting ``mav_table``;
                      a year missing from the table is a warning, not a block. Part-time training (weekly hours below
                      the setting ``ausbildung_fulltime_hours``, § 7a BBiG): the minimum is cut by the same share (Abs. 5),
                      the duration may grow to 1.5 × full time; a binding collective agreement may pay less (Abs. 3: warning)
  · §§ 7, 8 BBiG      credited months (employer change / shortening): entry year, training year, step-ups and the
                      minimum row count from start − credited months; without them the entry year is the start year
  · JArbSchG          under 18 at the start: § 8 (8 h a day, 40 h a week), § 15 (5-day week), § 19 (25–30 Werktage)
  · BUrlG / ArbZG     adults: § 3 BUrlG 24 Werktage, § 3 ArbZG 48 h a week
  · trainer           an active account, not the apprentice
No statutory minimum wage (§ 22 Abs. 3 MiLoG): labor_law.minimum_wage_floor is 0 for an apprentice. Paid a monthly
allowance, never by the hour: the contract keeps an hourly equivalent for cost reports only. A month in which training
starts or ends pays 1/30 per training day (§ 18 Abs. 1 Satz 2 BBiG); the employee's pay model switches on the start date.
The checklist is computed (only the dates HR enters are stored): IHK registration (§ 36 BBiG), training plan (§ 11 BBiG),
trainer named and qualified (§§ 28–30 BBiG, AEVO), Ausbildungsnachweis checked monthly (§ 14 Abs. 2 BBiG), exam
registrations (§§ 43, 48 BBiG), minors' medical exams (§§ 32, 33 JArbSchG), working time of minors (§§ 8, 14, 23 JArbSchG),
employer recognised by the IHK, never on an AÜG assignment. Every result is a hint for HR, not legal advice.
"""
from __future__ import annotations

import calendar
import json
import math
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.personnel import EmployeeContract
from backend.models.user import User
from backend.services import settings_store
from backend.services.contract_coverage import COVERING, contract_on, coverage

USUAL_MONTHS = (24, 36, 42)
MAV_STEPS = (1.18, 1.35, 1.40)   # § 17 Abs. 2 Satz 1 Nr. 2 BBiG: 2nd / 3rd / 4th year = 1st year + 18 / 35 / 40 %
END_TOLERANCE_DAYS = 7
IHK_DAYS = 14                    # "unverzüglich" (§ 36 Abs. 1 BBiG): red after two weeks without a registration date
OCCUPATIONS = [
    {"name": "Fachlagerist/in", "months": 24},
    {"name": "Fachkraft für Lagerlogistik", "months": 36},
    {"name": "Personaldienstleistungskaufmann/-frau", "months": 36},
    {"name": "Kaufmann/-frau für Büromanagement", "months": 36},
]
LIVE = COVERING   # which days each version covers: services/contract_coverage.py (one rule with payroll and MiLoG)


# ── dates and amounts ────────────────────────────────────────────────────────
def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def period_end(start: date, months: int) -> date:
    """Last day of a period of ``months`` from ``start``: 01.08.2026 + 36 → 31.07.2029."""
    return add_months(start, months) - timedelta(days=1)


def age_on(birth: Optional[date], day: date) -> Optional[int]:
    if not birth:
        return None
    return day.year - birth.year - ((day.month, day.day) < (birth.month, birth.day))


def years_of(months) -> int:
    return max(1, math.ceil(int(months or 12) / 12))


def _half_up(x: float) -> int:
    return int(math.floor(float(x) + 0.5))


def _num(x) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".") if x is not None else ""


def _eur(x) -> str:
    return f"{float(x):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def as_list(raw) -> list[float]:
    """allowance_by_year from JSON text, a list or a single number."""
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, (int, float)):
        raw = [raw]
    return [float(x) for x in raw if x not in (None, "")]


def _months_list(raw) -> list[str]:
    try:
        return sorted({str(m) for m in json.loads(raw or "[]") if isinstance(m, str) and len(m) == 7})
    except (TypeError, ValueError):
        return []


def credited_of(c) -> int:
    """Months of the same Berufsausbildung already done before this contract (employer change) or credited (§§ 7, 8 BBiG)."""
    try:
        return max(0, int(getattr(c, "credited_months", None) or 0))
    except (TypeError, ValueError):
        return 0


def training_origin(c) -> date:
    """When the Berufsausbildung began: contract start minus the credited months. Training years, step-ups (§ 17 Abs. 1
    Satz 2 BBiG) and the minimum-allowance row (§ 17 Abs. 2 BBiG) count from here."""
    return add_months(c.start_date, -credited_of(c))


def first_year(c) -> int:
    """Training year in which this contract starts (1 without credited months)."""
    return credited_of(c) // 12 + 1


def total_years(c) -> int:
    """Training years up to the end of this contract, counted from the original start."""
    return years_of(credited_of(c) + int(c.training_months or 12))


def contract_years(c) -> int:
    """How many training years this contract covers = how many amounts allowance_by_year needs."""
    return total_years(c) - first_year(c) + 1


def training_year(c, day: date) -> int:
    """1-based training year on ``day`` (0 before the start), counted from the original start of the training (credited
    months included), capped at the contract's last year."""
    if not c.start_date or day < c.start_date:
        return 0
    origin, n, k = training_origin(c), total_years(c), first_year(c)
    while k < n and add_months(origin, 12 * k) <= day:
        k += 1
    return k


def allowance_on(c, day: date) -> Optional[float]:
    """Monthly allowance on ``day``: allowance_by_year[0] is the contract's first training year (first_year)."""
    try:
        vals = as_list(c.allowance_by_year)
    except (TypeError, ValueError):
        vals = []
    if not vals and c.monthly_allowance:
        vals = [float(c.monthly_allowance)]
    if not vals:
        return None
    i = max(training_year(c, day), first_year(c)) - first_year(c)
    return vals[min(i, len(vals) - 1)]


def next_step(c, day: date) -> Optional[tuple[date, int, Optional[float]]]:
    """When the next training year starts, its number and allowance (None in the last year)."""
    year = training_year(c, day)
    if not c.start_date or year >= total_years(c):
        return None
    if not year:
        return c.start_date, first_year(c), allowance_on(c, c.start_date)
    begins = add_months(training_origin(c), 12 * year)
    return begins, year + 1, allowance_on(c, begins)


# ── statutory minimum allowance table (setting mav_table) ───────────────────
def mav_row(first: float) -> list[int]:
    return [_half_up(first)] + [_half_up(first * f) for f in MAV_STEPS]


def mav_table() -> dict[int, list[float]]:
    out: dict[int, list[float]] = {}
    for k, v in (settings_store.get("mav_table") or {}).items():
        try:
            out[int(k)] = [float(x) for x in v]
        except (TypeError, ValueError):
            continue
    return dict(sorted(out.items()))


def minimum_allowances(entry_year) -> Optional[list[float]]:
    return mav_table().get(int(entry_year)) if entry_year else None


def fulltime_hours() -> float:
    """Weekly hours of full-time training (setting ausbildung_fulltime_hours, Berufsschule included)."""
    try:
        return float(settings_store.get("ausbildung_fulltime_hours") or 40) or 40.0
    except (TypeError, ValueError):
        return 40.0


def part_time_share(weekly) -> float:
    """Share of full-time training: 1 for full time, e.g. 0.75 for 30 of 40 h (Teilzeitausbildung, § 7a BBiG)."""
    full, w = fulltime_hours(), float(weekly or 0)
    return w / full if 0 < w < full - 1e-9 else 1.0


def minimum_for(entry_year, weekly_hours) -> Optional[list[float]]:
    """Statutory minimum per training year 1–4: the row of the entry year (§ 17 Abs. 2 BBiG), in part-time training
    cut by no more than the training time (§ 17 Abs. 5 BBiG)."""
    row = minimum_allowances(entry_year)
    if not row:
        return None
    share = part_time_share(weekly_hours)
    return [round(float(x) * share, 2) for x in row]


def validate_mav_table(value) -> dict[str, list]:
    """Admin input → clean table. A row with only the 1st year gets years 2–4 from the statutory steps."""
    if not isinstance(value, dict) or not value:
        raise ValueError("最低津贴表格式：{入学年份: [第 1 年, 第 2 年, 第 3 年, 第 4 年]}")
    clean: dict[str, list] = {}
    for k, v in value.items():
        try:
            year = int(str(k).strip())
        except ValueError:
            raise ValueError(f"入学年份「{k}」不是年份")
        if not 2020 <= year <= 2100:
            raise ValueError(f"入学年份 {year} 不在 2020–2100 之间")
        if isinstance(v, (int, float)):
            v = [v]
        if not isinstance(v, list) or not 1 <= len(v) <= 4:
            raise ValueError(f"{year}：填 1 个（只填第 1 年，其余自动算）或 4 个金额")
        try:
            nums = [float(x) for x in v]
        except (TypeError, ValueError):
            raise ValueError(f"{year}：金额必须是数字")
        if any(not 0 < x < 5000 for x in nums):
            raise ValueError(f"{year}：金额要在 0–5000 € 之间")
        if len(nums) == 1:
            nums = [float(x) for x in mav_row(nums[0])]
        elif len(nums) < 4:
            raise ValueError(f"{year}：要么只填第 1 年（其余按 +18 / +35 / +40 % 自动算），要么 4 年都填")
        if any(b < a for a, b in zip(nums, nums[1:])):
            raise ValueError(f"{year}：后一年不能低于前一年")
        clean[str(year)] = [int(x) if float(x).is_integer() else round(x, 2) for x in nums]
    return dict(sorted(clean.items()))


# ── contract validation ─────────────────────────────────────────────────────
def _need(ok, message: str) -> None:
    if not ok:
        raise HTTPException(422, message)


def check_trainer(db: Session, username: str, emp: Optional[Employee]) -> User:
    u = db.scalar(select(User).where(User.username == username))
    _need(u is not None and u.is_active, f"带教人账号「{username}」不存在或已停用：请从下拉框里选一位在职同事")
    _need(not (emp is not None and emp.user_id and u.id == emp.user_id), "学徒不能做自己的带教人")
    return u


def entity_warnings(db: Session, emp: Optional[Employee], employer_id: Optional[int] = None) -> list[str]:
    """The employing GmbH should be recognised by the IHK as a training company (§§ 27, 32 BBiG). The employer is the one
    the training contract names (employer_id), else the employee's current employer."""
    if emp is None:
        return []
    employer_id = employer_id or emp.entity_id
    if not employer_id:
        return ["员工还没指定雇主公司：在合同里选是哪家 GmbH 雇用（集团方案建议学徒放在 CDW Projekt GmbH）"]
    from backend.models.group import LegalEntity
    from backend.services.group import roles_of
    e = db.get(LegalEntity, employer_id)
    if e is None:
        return []
    out = []
    if not e.ihk_training_registered:
        out.append(f"{e.name} 还没登记为 IHK 认可的培训企业：先约 IHK 培训顾问，认可后在「集团 › 公司」勾选「已在 IHK 登记为培训企业」")
    if "ausbildung" not in roles_of(e):
        out.append(f"{e.name} 的业务范围里没有「双元制学徒培训」：确认学徒放在哪家公司")
    return out


def check_contract(db: Session, body, employee_id: Optional[int] = None) -> tuple[list[str], dict]:
    """Validate a Berufsausbildungsvertrag (422 with the norm) → (warnings, values to store)."""
    g = lambda k: getattr(body, k, None)  # noqa: E731
    warnings: list[str] = []
    emp = db.get(Employee, employee_id) if employee_id else None
    _need(emp is None or (emp.source_type or "own") == "own", "只有本公司自己的员工能签培训合同（供应商的人不行）")
    occupation = (g("training_occupation") or "").strip()
    _need(occupation, "请填写培训职业（Ausbildungsberuf，例如 Fachlagerist/in）")
    _need(g("training_months"), "请填写培训期（月）：Fachlagerist/in 24、Fachkraft für Lagerlogistik 36 …")
    months = int(g("training_months"))
    weekly, wd = float(body.weekly_hours or 0), max(1, int(body.workdays_per_week or 5))
    full_time = fulltime_hours()
    part_time = 0 < weekly < full_time - 1e-9
    if part_time:  # Teilzeitausbildung: at most 50 % less training time, duration up to 1.5 × the full-time period
        _need(weekly >= full_time / 2 - 1e-9,
              f"Teilzeitausbildung 每周培训时间最多比全日制少 50 %（§ 7a Abs. 1 Satz 3 BBiG）：全日制 {_num(full_time)} 小时，"
              f"至少 {_num(full_time / 2)} 小时，合同写了 {_num(weekly)} 小时")
        regular = next((o["months"] for o in OCCUPATIONS if o["name"] == occupation), max(USUAL_MONTHS))
        limit = min(63, math.ceil(regular * 1.5))
        _need(12 <= months <= limit,
              f"Teilzeitausbildung 的培训期最长是全日制的 1.5 倍（§ 7a Abs. 2 BBiG）：全日制 {regular} 个月 → 最多 {limit} 个月，合同写了 {months} 个月")
        if months not in USUAL_MONTHS:
            warnings.append(f"Teilzeitausbildung（每周 {_num(weekly)} / {_num(full_time)} 小时）：培训期 {months} 个月按比例延长（§ 7a Abs. 2 BBiG），"
                            "IHK 登记时注明 Teilzeit；更多延长要 IHK 批准（§ 8 Abs. 2 BBiG）")
    else:
        _need(12 <= months <= 48, "培训期要在 12–48 个月之间（看培训条例 Ausbildungsordnung；Teilzeit 最多可延长到 1.5 倍，§ 7a Abs. 2 BBiG）")
        if months not in USUAL_MONTHS:
            warnings.append(f"培训期 {months} 个月：培训条例一般是 24 / 36 / 42 个月；缩短或延长要有 IHK 的书面批准（§ 8 BBiG），请存进档案")
    start = body.start_date
    expected = period_end(start, months)
    end = g("end_date")
    _need(end, f"培训合同必须写结束日期：{start:%d.%m.%Y} 起 {months} 个月 = {expected:%d.%m.%Y}（§ 21 Abs. 1 BBiG）")
    _need(abs((end - expected).days) <= END_TOLERANCE_DAYS,
          f"结束日期 {end:%d.%m.%Y} 和培训期对不上：{start:%d.%m.%Y} 起 {months} 个月应到 {expected:%d.%m.%Y}（§ 21 Abs. 1 BBiG）。"
          "IHK 批准缩短的，请把培训月数改成批准后的月数")
    lo, hi = period_end(start, 1), period_end(start, 4)
    probation = g("probation_end") or hi
    _need(lo <= probation <= hi, f"试用期必须 1–4 个月（§ 20 BBiG）：试用期结束日要在 {lo:%d.%m.%Y} 到 {hi:%d.%m.%Y} 之间")
    credited = credited_of(body)
    _need(credited < 48, f"已完成的培训月数 {credited} 太多：最多 47 个月（§§ 7, 8 BBiG）")
    probe = SimpleNamespace(start_date=start, training_months=months, credited_months=credited, allowance_by_year=None,
                            monthly_allowance=None)
    origin, first = training_origin(probe), first_year(probe)
    entry = int(g("entry_year") or origin.year)
    _need(start.year - 4 <= entry <= start.year, f"入学年份 {entry} 不对：不能晚于合同开始年份 {start.year}，也不能早于 {start.year - 4}")
    # an amendment that leaves start and credited months alone keeps the stored entry year (keep_entry_year), also on a
    # contract saved before this rule: checked against its own row with a warning instead of blocking every amendment
    kept = bool(g("keep_entry_year")) and entry != origin.year
    if kept:
        warnings.append(f"入学年份 {entry} 和培训开始年份 {origin.year} 不同（这份合同是在入学年份规则之前保存的）：这次修订沿用原来的"
                        f"入学年份，最低津贴仍按 {entry} 年入学检查。法定最低津贴按培训开始那一年算（§ 17 Abs. 2 BBiG），请核对；"
                        "需要更正的请联系管理员：修订时一并提交「已完成 / 已认可的培训月数」（没有就填 0），系统会重新推算入学年份")
    if not credited:
        # § 17 Abs. 2 BBiG: the minimum of the year the training begins — an earlier row only with credited training
        _need(kept or entry == start.year,
              f"入学年份 {entry} 和合同开始年份 {start.year} 不同：法定最低津贴按培训开始那一年算（§ 17 Abs. 2 BBiG）。"
              f"之前已在别的企业培训过（换培训企业）或 IHK 认可了缩短（§§ 7, 8 BBiG）的，请填「已完成 / 已认可的培训月数」，"
              f"系统会往前推算入学年份；否则入学年份就是 {start.year}")
    else:
        _need(kept or entry == origin.year,
              f"入学年份 {entry} 和已完成的 {credited} 个月对不上：{start:%d.%m.%Y} 往前 {credited} 个月 = {origin:%m/%Y} 开始培训，"
              f"入学年份应为 {origin.year}")
        warnings.append(f"已完成 / 已认可 {credited} 个月（§§ 7, 8 BBiG）：培训从 {origin:%m/%Y} 算起，这份合同从第 {first} 培训年开始，"
                        f"津贴每年 {origin:%d.%m.} 上涨（§ 17 Abs. 1 Satz 2 BBiG）。请把之前的培训合同或 IHK 的证明存进档案")
    n = contract_years(probe)
    try:
        allowances = as_list(g("allowance_by_year"))
    except (TypeError, ValueError):
        raise HTTPException(422, "培训津贴格式不对：每个培训年一个金额，例如 [724, 854, 977]")
    span = f"第 {first}–{first + n - 1} 培训年" if n > 1 else f"第 {first} 培训年"
    _need(len(allowances) >= n, f"请为每个培训年填月津贴：这份合同包括 {span}（{n} 个金额），现在填了 {len(allowances)} 个")
    allowances = [round(a, 2) for a in allowances[:n]]
    _need(all(a > 0 for a in allowances), "津贴必须大于 0")
    _need(all(b > a for a, b in zip(allowances, allowances[1:])), "津贴必须每个培训年都上涨（§ 17 Abs. 1 Satz 2 BBiG）")
    tarif_bound = bool(g("tarif_bound"))
    tariff = (g("tariff_name") or "").strip()
    if tarif_bound:
        _need(tariff, "受集体合同约束时请写明是哪份集体合同（Tarifvertrag 名称，例如 TV Ausbildung …），§ 17 Abs. 3 BBiG")
    minimum = minimum_for(entry, weekly)
    if minimum is None:
        warnings.append(f"最低津贴表里还没有 {entry} 年入学的数字，这次没有检查法定最低标准（§ 17 Abs. 2 BBiG）："
                        "请管理员在「学徒 / Ausbildung › 最低津贴表」补上 BIBB 公布的数字")
    else:
        basis = (f"§ 17 Abs. 2 BBiG，{entry} 年入学" +
                 (f"；Teilzeit {_num(weekly)} / {_num(full_time)} 小时按比例折算，§ 17 Abs. 5 BBiG" if part_time else ""))
        for i, a in enumerate(allowances):
            year = first + i
            floor = minimum[min(year, len(minimum)) - 1]
            if a >= floor - 0.004:
                continue
            msg = f"第 {year} 培训年津贴 {_eur(a)} € 低于法定最低标准 {_eur(floor)} €（{basis}）"
            if tarif_bound:
                warnings.append(f"{msg}：按集体合同「{tariff}」支付可以低于这个标准（§ 17 Abs. 3 BBiG）——请确认企业确实受这份集体合同约束"
                                "（会员或普遍适用，§ 3 Abs. 1 TVG），并把集体合同的津贴表存进档案")
            else:
                raise HTTPException(422, f"{msg}。只有受集体合同约束、按集体合同支付时才可以更低（§ 17 Abs. 3 BBiG）："
                                         "那样请勾选「受集体合同约束」并写明集体合同名称")
    school = g("school_days_per_week")
    if school is not None:
        _need(0 <= float(school) <= 5, "职业学校每周 0–5 天")
    else:
        warnings.append("职业学校每周几天还没填（看学校课表；上课时间算工作时间、照付津贴，§§ 15, 19 BBiG）")
    birth = emp.birth_date if emp else None
    age = age_on(birth, start)
    if emp is not None and age is None:
        warnings.append("员工出生日期没填：判断不了是否未成年，青少年劳动保护法（JArbSchG）的检查没有做。请先在「个人信息」补上")
    if age is not None and age < 18:
        _need(weekly <= 40 + 1e-9, f"未成年学徒（开始时 {age} 岁）每周最多 40 小时（§ 8 Abs. 1 JArbSchG），合同写了 {_num(weekly)} 小时")
        _need(wd <= 5, "未成年人每周最多工作 5 天（§ 15 JArbSchG）")
        _need(weekly / wd <= 8 + 1e-9, f"未成年人每天最多 8 小时（§ 8 Abs. 1 JArbSchG）：{_num(weekly)} 小时 ÷ {wd} 天 = {_num(weekly / wd)} 小时/天")
        jan1 = age_on(birth, date(start.year, 1, 1))
        werktage, norm = (30 if jan1 < 16 else 27 if jan1 < 17 else 25), "§ 19 Abs. 2 JArbSchG"
    else:
        _need(weekly <= 48 + 1e-9, f"每周最多 48 小时（§ 3 ArbZG），合同写了 {_num(weekly)} 小时")
        werktage, norm = 24, "§ 3 BUrlG"
    need_days = werktage * wd / 6  # Werktage are counted on a 6-day week
    vacation = g("vacation_days")
    if vacation is None:
        vacation = math.ceil(need_days - 1e-9)
    _need(float(vacation) >= need_days - 1e-9,
          f"年假至少 {werktage} 个 Werktage（{norm}）：按每周 {wd} 天折算 = {_num(need_days)} 天，合同写了 {vacation} 天")
    trainer = (g("trainer_username") or "").strip() or None
    if trainer:
        check_trainer(db, trainer, emp)
        if not g("trainer_aevo"):
            warnings.append("带教人还没登记 AEVO 带教资格（§ 30 BBiG）：没有合格带教人，IHK 一般不登记这份合同")
    else:
        warnings.append("还没指定带教人（Ausbilder/in）：签约前定好，并且要有 AEVO 带教资格（§§ 28, 30 BBiG）")
    warnings += entity_warnings(db, emp, g("employer_entity_id"))
    from backend.services.access import business_date
    today = business_date()
    probe.allowance_by_year = allowances
    current = allowance_on(probe, max(today, start))
    return warnings, {
        "training_occupation": occupation[:120], "training_months": months, "entry_year": entry,
        "allowance_by_year": json.dumps(allowances), "monthly_allowance": current,
        "school_days_per_week": float(school) if school is not None else None,
        "probation_end": probation, "vacation_days": int(vacation), "trainer_username": trainer,
        "trainer_aevo": bool(g("trainer_aevo")), "credited_months": credited,
        "tarif_bound": tarif_bound, "tariff_name": tariff[:120] if tarif_bound else None,
        # cost reports only; pay is the monthly allowance (pay_type "salary"), never hours × rate
        "hourly_rate": round(current * 3 / 13 / weekly, 2) if weekly else 0.01,
    }


# ── who is an apprentice / placements / payroll ────────────────────────────
def training_contracts(db: Session, employee_id: int, start: date, end: Optional[date]) -> list[EmployeeContract]:
    """Training contract versions that cover at least one day of [start, end] (contract_coverage)."""
    return [x.contract for x in coverage(db, employee_id, start, end, "ausbildung")]


def assignment_check(db: Session, employee_id: int, package, start: date, end: Optional[date]) -> list[str]:
    """Placing an apprentice: never on an AÜG work package (422); elsewhere a reminder that only work belonging
    to the training plan is allowed (§ 14 Abs. 3 BBiG)."""
    if not training_contracts(db, employee_id, start, end):
        return []
    if getattr(package, "delivery_model", None) == "aueg":
        raise HTTPException(422, "学徒不能作为派遣员工派到客户那里：培训合同的目的是培训（§ 14 BBiG），按 AÜG 出借学徒一般不允许"
                                 "（需 IHK 或律师确认）。请安排到承揽项目或本公司自己的现场，并且只做培训计划里的工作。")
    out = ["这是学徒：只能安排和培训有关的工作（§ 14 Abs. 3 BBiG），由带教人或他指定的人带；请确认这个工作包的内容在培训计划里"]
    contract_id = getattr(package, "customer_contract_id", None)
    from backend.services.contract_coverage import employer_on
    employer = employer_on(db, employee_id, start)   # the employer of the training contract on the first day placed
    if contract_id and employer:
        from backend.models.domain import CustomerContract
        owner = db.scalar(select(CustomerContract.entity_id).where(CustomerContract.id == contract_id))
        if owner and owner != employer:
            out.append("这个工作包属于集团另一家公司：学徒去别家公司的现场培训要签「合作培训协议（Verbundausbildung）」，不能按集团内派遣处理")
    return out


def training_days(db: Session, employee_id: int, start: date, end: date) -> dict[date, EmployeeContract]:
    """Calendar days between start and end on which a training contract is the valid contract → that contract version
    (contract_coverage: an amended version only up to its revision, a cancelled one never)."""
    contracts = coverage(db, employee_id, start, end)
    out: dict[date, EmployeeContract] = {}
    if not any(x.contract.contract_type == "ausbildung" for x in contracts):
        return out
    d = start
    while d <= end:
        c = contract_on(contracts, d)
        if c is not None and c.contract_type == "ausbildung":
            out[d] = c
        d += timedelta(days=1)
    return out


def apprentices_in(db: Session, start: date, end: date) -> list[int]:
    """Employees with a training contract covering a day of [start, end] — payroll pays them the allowance whatever the
    pay model says."""
    candidates = set(db.scalars(select(EmployeeContract.employee_id).where(
        EmployeeContract.contract_type == "ausbildung", EmployeeContract.status.in_(LIVE),
        EmployeeContract.start_date <= end, or_(EmployeeContract.end_date.is_(None), EmployeeContract.end_date >= start),
    )).all())
    return sorted({x.contract.employee_id for x in coverage(db, candidates, start, end, "ausbildung")})


def allowance_for_month(db: Session, employee_id: int, period: str, only=None) -> Optional[float]:
    """The allowance an apprentice is owed for a payroll month (§ 17 BBiG). In training the whole month: the monthly amount
    of the training year (a month in which the next training year starts is split by calendar days). Training starts or ends
    during the month: 1/30 of the monthly amount for each calendar day of training (§ 18 Abs. 1 Satz 2 BBiG: the month counts
    as 30 days); the other days are paid under the other contract. None = no training contract that month.
    only(day) → bool: just these days (one employment relationship when the employer changes during the month; its days
    count by 1/30 like any part of a month)."""
    y, m = map(int, period.split("-"))
    start, end = date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
    days = training_days(db, employee_id, start, end)
    if only is not None:
        days = {d: c for d, c in days.items() if only(d)}
    amounts = [a for a in (allowance_on(c, d) for d, c in days.items()) if a is not None]
    if not amounts:
        return None
    if len(days) == (end - start).days + 1:
        return round(sum(amounts) / len(amounts), 2)
    return round(sum(amounts) / 30, 2)


# ── checklist ───────────────────────────────────────────────────────────────
def _item(key: str, label: str, state: str, detail: str = "", norm: str = "", action: Optional[str] = None) -> dict:
    return {"key": key, "label": label, "state": state, "detail": detail, "norm": norm, "action": action}


def _ym(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _label_ym(s: str) -> str:
    return f"{s[5:]}/{s[:4]}"


def _night(start_time, end_time) -> bool:
    """Any part of the shift between 20:00 and 06:00 (§ 14 JArbSchG)."""
    def minutes(v):
        try:
            h, m = str(v).split(":")[:2]
            return int(h) * 60 + int(m)
        except (TypeError, ValueError):
            return None
    a, b = minutes(start_time), minutes(end_time)
    if a is None or b is None:
        return False
    return a < 6 * 60 or b > 20 * 60 or b < a


def checklist(db: Session, c: EmployeeContract, emp: Employee, today: date) -> list[dict]:
    """What is still open for one apprentice: bad = act now, warn = soon / to check, ok = done, todo = later."""
    from backend.models.timesheet import Timesheet
    from backend.services.labor_law import is_aueg_on
    items: list[dict] = []
    start, end, months = c.start_date, c.end_date, int(c.training_months or 12)
    signed = c.signed_date or (c.created_at.date() if c.created_at else start)

    if c.ihk_registered_at:
        items.append(_item("ihk", "IHK 登记", "ok", f"{c.ihk_registered_at:%d.%m.%Y} 已交 IHK", "§ 36 BBiG", "ihk"))
    else:
        days = (today - signed).days
        items.append(_item("ihk", "IHK 登记", "bad" if days > IHK_DAYS else "warn",
                           f"签约 {days} 天了还没交 IHK 登记（应当立即办理）" if days > 0 else "签好合同后立即交 IHK 申请登记",
                           "§ 36 BBiG", "ihk"))
    if c.training_plan_file_id:
        items.append(_item("plan", "企业培训计划", "ok", "已上传", "§ 11 Abs. 1 Nr. 1, § 14 Abs. 1 Nr. 1 BBiG", "plan"))
    else:
        items.append(_item("plan", "企业培训计划", "bad" if today >= start else "warn",
                           "按培训条例的大纲写本企业的培训计划（合同附件），上传 PDF", "§ 11 Abs. 1 Nr. 1, § 14 Abs. 1 Nr. 1 BBiG", "plan"))
    trainer = db.scalar(select(User).where(User.username == c.trainer_username)) if c.trainer_username else None
    if not c.trainer_username:
        items.append(_item("trainer", "带教人", "bad", "还没指定带教人", "§ 28 BBiG", "edit"))
    elif trainer is None or not trainer.is_active:
        items.append(_item("trainer", "带教人", "bad", f"带教人账号「{c.trainer_username}」已停用：请换一位", "§ 28 BBiG", "edit"))
    else:
        items.append(_item("trainer", "带教人", "ok", trainer.display_name or trainer.username, "§ 28 BBiG", "edit"))
    items.append(_item("aevo", "带教资格 AEVO", "ok" if c.trainer_aevo else "bad",
                       "已登记" if c.trainer_aevo else "带教人要通过 IHK 的带教资格考试（AEVO）；考下来后在这里勾选", "§ 30 BBiG, AEVO", "edit"))

    checked = _months_list(c.report_checked_months)
    if today < start:
        items.append(_item("report", "培训记录（Berichtsheft）检查", "todo", "开始后每月检查一次学徒的培训记录", "§ 14 Abs. 2 BBiG", "report"))
    else:
        last = min(today, end) if end else today
        required, d = [], date(start.year, start.month, 1)
        while _ym(d) < _ym(last):
            required.append(_ym(d))
            d = add_months(d, 1)
        if today > last and _ym(last) not in required:
            required.append(_ym(last))
        missing = [m for m in required if m not in checked]
        prev = _ym(add_months(date(today.year, today.month, 1), -1))
        if not missing:
            state, detail = ("ok", f"最近一次：{_label_ym(checked[-1])}") if checked else ("todo", "本月底第一次检查")
        elif missing == [prev]:
            state, detail = "warn", f"上个月（{_label_ym(prev)}）的培训记录还没检查"
        else:
            state, detail = "bad", f"{len(missing)} 个月没检查：{'、'.join(_label_ym(m) for m in missing[-4:])}"
        items.append(_item("report", "培训记录（Berichtsheft）检查", state, detail, "§ 13 Satz 2 Nr. 7, § 14 Abs. 2 BBiG", "report"))

    half = add_months(start, months // 2)
    if c.interim_exam_registered_at:
        items.append(_item("interim", "中期考试报名", "ok", f"{c.interim_exam_registered_at:%d.%m.%Y} 已报名", "§ 48 BBiG", "edit"))
    else:
        state = "bad" if today >= half else "warn" if today >= add_months(half, -6) else "todo"
        items.append(_item("interim", "中期考试报名", state,
                           f"中期考试（Zwischenprüfung 或 Abschlussprüfung Teil 1，看培训条例）约在 {half:%m/%Y}；IHK 会发报名通知",
                           "§ 48 BBiG", "edit"))
    if c.final_exam_registered_at:
        items.append(_item("final", "结业考试报名", "ok", f"{c.final_exam_registered_at:%d.%m.%Y} 已报名", "§§ 37, 43 BBiG", "edit"))
    elif end:
        state = "bad" if today >= add_months(end, -3) else "warn" if today >= add_months(end, -6) else "todo"
        items.append(_item("final", "结业考试报名", state, f"结业 {end:%d.%m.%Y}；报名截止日按 IHK 通知（需确认）", "§§ 37, 43 BBiG", "edit"))

    age_start, age_now = age_on(emp.birth_date, start), age_on(emp.birth_date, today)
    if age_start is None:
        items.append(_item("birth", "出生日期", "warn", "没填：判断不了是否未成年（JArbSchG）。请在人事档案「个人信息」补上", "JArbSchG"))
    elif age_start < 18:
        ex = c.health_exam_initial_at
        if ex and add_months(start, -14) <= ex <= start:
            items.append(_item("exam1", "未成年人入职体检", "ok", f"{ex:%d.%m.%Y}", "§ 32 JArbSchG", "edit"))
        else:
            detail = ("体检在入职之后：未成年人要在开始工作前体检" if ex and ex > start else
                      "体检超过 14 个月了，要重新做" if ex else "没有登记体检证明：没有证明不能开始工作")
            soon = (start - today).days <= 14
            items.append(_item("exam1", "未成年人入职体检", "bad" if ex or soon else "warn", detail, "§ 32 JArbSchG", "edit"))
        anniversary = add_months(start, 12)
        if age_on(emp.birth_date, anniversary) < 18:
            fu = c.health_exam_followup_at
            if fu and fu >= add_months(anniversary, -3):
                items.append(_item("exam2", "满一年复查体检", "ok", f"{fu:%d.%m.%Y}", "§ 33 JArbSchG", "edit"))
            else:
                state = ("bad" if today >= anniversary else "warn" if today >= add_months(anniversary, -3) else "todo")
                detail = (f"入职满一年（{anniversary:%d.%m.%Y}）要出示第一次复查证明；超过 14 个月没有证明就不能继续雇用"
                          if state != "todo" else f"{add_months(anniversary, -3):%d.%m.%Y} 起做复查体检")
                items.append(_item("exam2", "满一年复查体检", state, detail, "§ 33 JArbSchG", "edit"))
    if age_now is not None and age_now < 18:
        if (emp.settlement_type or "hourly") in {"piece", "container"}:
            items.append(_item("piece", "未成年人不计件", "bad", "员工档案的结算方式是计件 / 按柜：未成年人不能做按量计酬的活", "§ 23 JArbSchG"))
        rows = db.scalars(select(Timesheet).where(Timesheet.employee_id == emp.id, Timesheet.work_date >= today - timedelta(days=60),
                                                  Timesheet.work_date <= today, Timesheet.approval_status != "rejected")).all()
        over = sum(1 for t in rows if float(t.hours or 0) > 8.01)
        night = sum(1 for t in rows if _night(t.start_time, t.end_time))
        items.append(_item("youth_time", "未成年人工时", "bad" if over or night else "ok",
                           f"近 60 天：{over} 天超过 8 小时、{night} 天在 20:00–6:00 之间工作" if over or night else "近 60 天没有超时或夜班",
                           "§§ 8, 14 JArbSchG"))

    current = allowance_on(c, today)
    minimum = minimum_for(c.entry_year, c.weekly_hours)
    year = max(first_year(c), training_year(c, today))   # counted from the original start (credited months)
    if current is not None and minimum and not c.tarif_bound:  # a binding tariff may be lower (§ 17 Abs. 3 BBiG)
        floor = minimum[min(year, len(minimum)) - 1]
        if current < floor - 0.004:
            items.append(_item("mav", "津贴不低于法定最低", "bad", f"第 {year} 年 {_eur(current)} € < 最低 {_eur(floor)} €",
                               "§ 17 Abs. 2, 5 BBiG"))
    if current is not None and today < start:
        # signed ahead: the pay model changes on the start date (HR job), until then the current contract pays
        items.append(_item("pay", "工资按月津贴发", "todo",
                           f"{start:%d.%m.%Y} 开始：那天系统自动改成每月 {_eur(current)} € 培训津贴；在那之前照旧按现在的合同发工资",
                           "§ 17 Abs. 1, § 18 Abs. 1 BBiG"))
    elif current is not None and ((emp.pay_type or "hourly") != "salary" or abs(float(emp.monthly_salary or 0) - current) > 0.004):
        items.append(_item("pay", "工资按月津贴发", "warn",
                           f"员工档案：{'固定月薪 ' + _eur(emp.monthly_salary) + ' €' if emp.pay_type == 'salary' else '按小时计薪'}；"
                           f"第 {year} 年应为每月 {_eur(current)} €。点「同步津贴」", "§ 17 BBiG", "sync"))
    step = next_step(c, today)
    if step and step[2] is not None and 0 <= (step[0] - today).days <= 31:
        items.append(_item("step", "津贴升级", "warn",
                           f"{step[0]:%d.%m.%Y} 起第 {step[1]} 培训年：每月 {_eur(step[2])} €。请财务同时改 DATEV 主数据", "§ 17 Abs. 1 BBiG"))
    if end and 0 <= (end - today).days <= 92:
        items.append(_item("end", "结业后留不留用", "warn",
                           f"{end:%d.%m.%Y} 结业：提前书面说清楚是否留用——结业后没有约定就继续上班，自动成为无固定期限劳动关系", "§ 24 BBiG"))
    for w in entity_warnings(db, emp, c.employer_entity_id):
        items.append(_item("entity", "雇主公司是 IHK 认可的培训企业", "warn", w, "§§ 27, 32 BBiG"))
    if is_aueg_on(db, emp.id, today):
        items.append(_item("aueg", "不能作为派遣员工", "bad", "学徒现在在派遣（AÜ）工作包上：请立即在「驻场编制」调走（需 IHK / 律师确认）", "§ 14 BBiG"))
    return items


def template_values(db: Session, c: EmployeeContract) -> dict:
    """Values for the Berufsausbildungsvertrag Muster (AV_AUSBILDUNG) that the contract already knows."""
    try:
        vals = as_list(c.allowance_by_year)
    except (TypeError, ValueError):
        vals = []
    trainer = db.scalar(select(User).where(User.username == c.trainer_username)) if c.trainer_username else None
    probation = None
    if c.start_date and c.probation_end:
        probation = max(1, min(4, round(((c.probation_end + timedelta(days=1)) - c.start_date).days / 30.44)))
    out = {"beruf": c.training_occupation, "dauer_monate": str(c.training_months or ""), "probezeit": str(probation or ""),
           "berufsschultage": _num(c.school_days_per_week) if c.school_days_per_week is not None else "",
           "ausbilder": (trainer.display_name or trainer.username) if trainer else ""}
    first = first_year(c)   # allowance_by_year[0] is the contract's first training year (credited months)
    for i in range(1, 5):
        k = i - first
        out[f"verguetung_{i}"] = (f"{_eur(vals[k])} EUR" if 0 <= k < len(vals) else
                                  "angerechnet" if k < 0 and vals else "entfällt" if vals else "")
    return {k: v for k, v in out.items() if v}


def summary(db: Session, c: EmployeeContract, emp: Employee, today: date, can_see_pay: bool = True) -> dict:
    items = checklist(db, c, emp, today)
    minimum = None if c.tarif_bound else minimum_for(c.entry_year, c.weekly_hours)  # tariff: § 17 Abs. 3 BBiG
    n, first = total_years(c), first_year(c)
    year = training_year(c, today)
    trainer = db.scalar(select(User).where(User.username == c.trainer_username)) if c.trainer_username else None
    try:
        by_year = as_list(c.allowance_by_year)
    except (TypeError, ValueError):
        by_year = []
    age = age_on(emp.birth_date, today)
    return {
        "contract_id": c.id, "contract_no": c.contract_no, "status": c.status, "employee_id": emp.id, "emp_no": emp.emp_no,
        "name": emp.name, "entity_id": c.employer_entity_id or emp.entity_id, "occupation": c.training_occupation, "training_months": c.training_months,
        "start_date": c.start_date, "end_date": c.end_date, "probation_end": c.probation_end, "signed_date": c.signed_date,
        "entry_year": c.entry_year, "training_year": year, "training_years": n,
        "allowance": allowance_on(c, today) if can_see_pay else None,
        "minimum": (minimum[min(max(first, year), len(minimum)) - 1] if minimum else None),
        "allowance_by_year": by_year if can_see_pay else [],
        "minimum_by_year": ([minimum[min(first + i, len(minimum)) - 1] for i in range(contract_years(c))] if minimum else None),
        "credited_months": credited_of(c), "first_training_year": first, "tarif_bound": bool(c.tarif_bound),
        "tariff_name": c.tariff_name,
        "school_days_per_week": c.school_days_per_week, "weekly_hours": c.weekly_hours,
        "trainer_username": c.trainer_username, "trainer_name": (trainer.display_name or trainer.username) if trainer else None,
        "trainer_aevo": bool(c.trainer_aevo), "ihk_registered_at": c.ihk_registered_at, "has_plan": bool(c.training_plan_file_id),
        "interim_exam_registered_at": c.interim_exam_registered_at, "final_exam_registered_at": c.final_exam_registered_at,
        "health_exam_initial_at": c.health_exam_initial_at, "health_exam_followup_at": c.health_exam_followup_at,
        "report_checked_months": _months_list(c.report_checked_months), "minor": (age < 18) if age is not None else None,
        "checklist": items, "open_bad": sum(1 for i in items if i["state"] == "bad"),
        "open_warn": sum(1 for i in items if i["state"] == "warn"),
        "template_values": template_values(db, c) if can_see_pay else {},
    }
