"""
渊博579 HR V7 — 作业数据接入服务

把任意来源（手工 / 扫码 / Excel / WMS API 推送）的作业记录规范化为 OperationLog：
  1. 字段规范化：各系统导出列名 → 标准字段（中/英/德列名同义词 + 系统预设 + 自定义映射）
  2. 员工匹配：工号 → 操作员映射(OperatorAlias) → 工号=账号 → 姓名
  3. 作业类型匹配：我们 WMS 的记录和 ret_*/vas_* 事件：WMS 动作映射表 → 代码 → 名称 → 关键词（关键词只在前三步都对不上时才用）；
     其他来源（客户文件、别的系统推送）和以前完全一样，退货新代码只接以前对不上的文字（只指种子自己新建的那几行；
     HR 以前用同样代码建过的作业类型照旧参与匹配）；客户自己的作业类型优先，别的客户的不抢通用的
  4. 幂等：同一来源的 external_ref 只入库一次，WMS 重复推送不会重复计数；我们 WMS 的 work_ref（vas:… / ret:…）按「同一人同一步骤」只记一次
未识别员工/作业类型的记录以 status=unmatched 保存，补充映射后可一键重新匹配。

注意：马帮/领星/易仓的预设列名基于常见导出字段整理，各账号的导出模板可自定义，
      首次接入时请用 dry_run 预览核对，必要时在接入源上配置 field_mapping 覆盖。
"""
from __future__ import annotations
import codecs
import csv
import hashlib
import io
import json
import re
from datetime import date, datetime, timedelta
from typing import Any, Callable, Iterable, Optional
from sqlalchemy import and_, false, func, or_, select
from sqlalchemy.orm import Session

from backend.nul import clean_text
from backend.models.employee import Employee
from backend.models.operation import OperationLog, OperationType, OperatorAlias
from backend.models.verification import VerificationCase
from backend.services.emp_no import MAX_LENGTH as EMP_NO_MAX_LENGTH, emp_no_problem, normalize_emp_no, normalize_name
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services.settlement_calc import compute_hours

# ── 标准字段 → 常见列名同义词 ────────────────────────────────────────────
FIELD_ALIASES: dict[str, list[str]] = {
    "external_ref": ["external_ref", "id", "task_id", "record_id", "log_id", "作业单号", "任务号", "任务ID",
                     "流水号", "记录ID", "单据编号"],
    "emp_no": ["emp_no", "employee_no", "工号", "员工编号", "员工工号", "Personalnummer"],
    "operator": ["operator", "operator_account", "operator_name", "user", "username", "account", "操作人",
                 "操作员", "操作人员", "作业人", "作业人员", "拣货员", "拣货人", "打包员", "打包人", "上架人",
                 "收货人", "员工", "员工姓名", "姓名", "Mitarbeiter", "Bearbeiter"],
    "work_date": ["work_date", "date", "日期", "作业日期", "操作日期", "业务日期", "Datum"],
    "timestamp": ["timestamp", "time", "datetime", "操作时间", "作业时间", "完成时间", "扫描时间", "创建时间",
                  "Zeitpunkt"],
    "op": ["op_code", "op", "operation", "op_type", "task_type", "作业类型", "操作类型", "任务类型", "作业环节",
           "作业节点", "操作节点", "工序", "Tätigkeit", "Vorgang"],
    "qty": ["qty", "quantity", "pieces", "count", "数量", "件数", "商品数量", "作业数量", "产品数量", "SKU数量",
            "Menge", "Stück"],
    "error_qty": ["error_qty", "errors", "差错数", "异常数量", "错误数量", "Fehler"],
    "hours": ["hours", "工时", "时长", "作业时长(小时)", "Stunden"],
    "start_time": ["start_time", "开始时间", "Beginn"],
    "end_time": ["end_time", "结束时间", "Ende"],
    "warehouse_code": ["warehouse_code", "warehouse", "仓库", "仓库代码", "仓库编码", "Lager"],
    "client": ["client", "customer", "客户", "客户名称", "客户代码", "货主", "Kunde"],
    "ref_no": ["ref_no", "order_no", "单号", "订单号", "出库单号", "入库单号", "波次号", "拣货单号", "柜号",
               "container_no", "项目号", "Auftrag", "work_reference", "作业引用"],
    "notes": ["notes", "remark", "备注", "Bemerkung"],
    # one unit of work shared by several events of one person (our WMS: one value-added-service completion step,
    # vas:{order}:{done after the step}): the idempotency key of an API push, only under this exact field name (see
    # work_ref_key). Elsewhere — a file column, an alias, a source's field mapping — it is only a reference number:
    # an order number shared by several workers must never swallow their rows.
    "work_ref": ["work_ref"],
}

# Our WMS used to send both stock-flow halves of one value-added service as work events: an out leg (−) and an in
# leg (+), the outbox taking absolute values. Relabel was then counted twice ('label' matches LABEL in both legs) and
# kitting / de-kitting legs matched nothing (docs/WMS作业中枢与仓库方系统对接方案.md 6.2 #11). The WMS now sends one
# event per completion (vas_<service>, the real quantity, a shared work_ref); events of older WMS versions are read
# here: only the leg that equals the work done counts — relabelled units, kits built, kits taken apart — as the
# single event; the other leg is a stock movement and is not recorded.
VAS_STOCK_LEGS: dict[str, Optional[str]] = {
    "vas_relabel_out": None, "vas_relabel_in": "vas_relabel",
    "vas_kitting_out": None, "vas_kitting_in": "vas_kitting",
    "vas_dekitting_out": "vas_dekitting", "vas_dekitting_in": None,
}

# ── 系统预设（追加的列名同义词） ─────────────────────────────────────────
SYSTEM_PRESETS: dict[str, dict[str, Any]] = {
    "generic": {
        "label": "通用模板 / 本系统模板",
        "aliases": {},
    },
    "mabang": {
        "label": "马帮 ERP/WMS",
        "aliases": {
            "operator": ["配货员", "复核员", "包装员", "称重员"],
            "op": ["作业类型名称"],
            "ref_no": ["包裹号", "马帮订单号"],
            "qty": ["配货数量", "复核数量"],
        },
    },
    "lingxing": {
        "label": "领星 ERP / 海外仓 WMS",
        "aliases": {
            "operator": ["操作账号", "作业人账号"],
            "ref_no": ["出库单号", "入库单号", "货件单号", "Shipment ID", "FBA号"],
            "client": ["客户简称"],
            "qty": ["实际数量", "完成数量"],
        },
    },
    "eccang": {
        "label": "易仓 WMS/OMS",
        "aliases": {
            "operator": ["操作人账号", "作业员"],
            "ref_no": ["订单号(参考号)", "参考号", "跟踪号"],
            "client": ["客户代码"],
            "qty": ["操作数量"],
        },
    },
    "ybkpi": {
        "label": "YBKPI（ybkpi.com）",
        "aliases": {
            "operator": ["员工账号", "工号/账号", "人员"],
            "ref_no": ["单据号", "批次号"],
        },
    },
    "container_app": {
        "label": "卸柜记录软件",
        "aliases": {
            "ref_no": ["柜号", "集装箱号", "Containernummer"],
        },
    },
}

DEFAULT_SYSTEMS = list(SYSTEM_PRESETS.keys())


def _norm_key(k: Any) -> str:
    return str(k or "").strip().lower().replace(" ", "").replace("（", "(").replace("）", ")")


def build_header_map(headers: Iterable[str], system: str = "generic",
                     override: Optional[dict] = None) -> dict[str, str]:
    """Return {canonical_field: source_header} for the given source headers."""
    headers = [h for h in headers if h is not None]
    by_norm = {_norm_key(h): h for h in headers}
    result: dict[str, str] = {}
    if override:
        for field, src in override.items():
            if src and _norm_key(src) in by_norm:
                result[field] = by_norm[_norm_key(src)]
    extra = SYSTEM_PRESETS.get(system, {}).get("aliases", {})
    for field, aliases in FIELD_ALIASES.items():
        if field in result:
            continue
        for a in list(extra.get(field, [])) + aliases:
            if _norm_key(a) in by_norm:
                result[field] = by_norm[_norm_key(a)]
                break
    return result


# ── 值解析 ───────────────────────────────────────────────────────────────
def parse_number(v: Any, default: float = 0.0) -> float:
    if v is None or v == "":
        return default
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "").replace("€", "")
    if "," in s and "." in s:  # 1.234,5 (DE) or 1,234.5 (EN)
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return default


def parse_datetime(v: Any) -> Optional[datetime]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    if isinstance(v, (int, float)) and 20000 < float(v) < 80000:  # Excel serial date
        return datetime(1899, 12, 30) + timedelta(days=float(v))
    s = str(v).strip().replace("T", " ").split("+")[0].rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
                "%Y/%m/%d", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def parse_hhmm(v: Any) -> Optional[str]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.strftime("%H:%M")
    if hasattr(v, "strftime"):
        return v.strftime("%H:%M")
    s = str(v).strip()
    dt = parse_datetime(s)
    if dt and (" " in s or "T" in s):
        return dt.strftime("%H:%M")
    parts = s.split(":")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1][:2].isdigit():
        return f"{int(parts[0]):02d}:{int(parts[1][:2]):02d}"
    return None


def normalize_record(raw: dict, header_map: dict[str, str]) -> dict:
    """Map a raw source row to canonical fields."""
    def g(field):
        src = header_map.get(field)
        return raw.get(src) if src is not None else None

    ts = parse_datetime(g("timestamp"))
    wd = parse_datetime(g("work_date")) or ts
    rec = {
        "external_ref": str(g("external_ref")).strip() if g("external_ref") not in (None, "") else None,
        "emp_no": str(g("emp_no")).strip() if g("emp_no") not in (None, "") else None,
        "operator": str(g("operator")).strip() if g("operator") not in (None, "") else None,
        "work_date": wd.date() if wd else None,
        "op": str(g("op")).strip() if g("op") not in (None, "") else None,
        "qty": parse_number(g("qty"), default=1.0),
        "error_qty": parse_number(g("error_qty")),
        "hours": parse_number(g("hours")),
        "start_time": parse_hhmm(g("start_time")),
        "end_time": parse_hhmm(g("end_time")),
        "warehouse_code": str(g("warehouse_code")).strip() if g("warehouse_code") not in (None, "") else None,
        "client": str(g("client")).strip() if g("client") not in (None, "") else None,
        "ref_no": str(g("ref_no")).strip()[:60] if g("ref_no") not in (None, "") else None,
        "notes": str(g("notes")).strip() if g("notes") not in (None, "") else None,
        "work_ref": str(g("work_ref")).strip()[:200] if g("work_ref") not in (None, "") else None,
    }
    if ts and not rec["start_time"] and not rec["end_time"] and " " in str(g("timestamp") or ""):
        rec["end_time"] = ts.strftime("%H:%M")
    return rec


def read_tabular_file(filename: str, content: bytes) -> list[dict]:
    """Read CSV or XLSX into a list of row dicts (first row = header)."""
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        header = None
        out = []
        for row in it:
            if header is None:
                if row and any(c not in (None, "") for c in row):
                    header = [str(c).strip() if c is not None else "" for c in row]
                continue
            if not row or all(c in (None, "") for c in row):
                continue
            out.append({header[i]: row[i] for i in range(min(len(header), len(row))) if header[i]})
        wb.close()
        return out
    # a UTF-32 / UTF-16 file (Excel's 「Unicode 文本」) is decoded as that — by its byte order mark, BEFORE the NULs are taken out: as
    # latin-1 its mark would be the first characters of the first column name (外部单号 would silently be unknown) and every other
    # character would be followed by a NUL that the cleaning below removes
    if content.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encodings = ("utf-32",)
    elif content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "gb18030", "latin-1")
    for enc in encodings:
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("文件编码无法识别（UTF-16 / UTF-32 文件损坏）")
    text = clean_text(text)   # F-26: two rows that differ only by a NUL are the same row (the database drops it, the key would collide)
    sample = text[:4096]
    delim = ";" if sample.count(";") > sample.count(",") else ("\t" if sample.count("\t") > sample.count(",") else ",")
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    return [{(k or "").strip(): v for k, v in row.items()} for row in reader if any((v or "").strip() for v in row.values())]


def normalize_operator_mapping(mapping: Optional[dict[str, Any]]) -> dict[str, str]:
    """Normalize source-specific WMS operator → employee-number mappings."""
    if not mapping:
        return {}
    if not isinstance(mapping, dict):
        raise ValueError("operator_mapping must be an object")
    normalized: dict[str, str] = {}
    for raw_alias, raw_emp_no in mapping.items():
        alias = str(raw_alias or "").strip().casefold()
        emp_no = normalize_emp_no(raw_emp_no) or ""   # 0.12: the value is an employee number, normalised like every input
        if not alias or not emp_no:
            raise ValueError("operator_mapping keys and employee numbers cannot be empty")
        if alias in normalized and normalized[alias] != emp_no:
            raise ValueError(f"operator_mapping contains a case-insensitive duplicate: {raw_alias}")
        normalized[alias] = emp_no
    return normalized


# our WMS's work references, each only together with its op prefix (wms ext.hrjobs.hr_work_event):
#   vas:{order id}:{done after the step}  with op vas_<service>  — one value-added-service completion step
#   ret:{unit id}:{step} / ret:{return id}:receipt  with op ret_<step>  — one completed returns step of one unit
#                                                                          (per-unit events, contract C1)
WMS_WORK_REFS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"^vas:[^:\s]{1,64}:\d{1,9}$"), "vas_"),
    (re.compile(r"^ret:[^:\s]{1,64}:[A-Za-z0-9_-]{1,32}$"), "ret_"),
)
WMS_WORK_REF = WMS_WORK_REFS[0][0]   # the value-added-service format (kept for callers of the earlier name)


def is_wms_work_ref(work_ref: Any, op: Any) -> bool:
    """Is (work_ref, op) one of our WMS's formats: vas:… with op vas_…, or ret:… with op ret_… — exactly these pairs."""
    ref, action = str(work_ref or ""), str(op or "").strip().lower()
    return any(pattern.match(ref) and action.startswith(prefix) for pattern, prefix in WMS_WORK_REFS)


def work_ref_key(rec: dict, source: str, header_map: dict[str, str]) -> Optional[str]:
    """The idempotency key part of a shared work reference, or None: only an API push's own field `work_ref` (not a
    file, not a field mapped onto it) in one of our WMS's formats (is_wms_work_ref: vas:… with an op vas_<service>,
    ret:… with an op ret_<step>) counts — a client system sending its order number as work_ref keeps every event (two
    events of one person on one order are two records; the value is kept as reference number) — and the person is part
    of it: one completion step of one person is recorded once; two people on the same reference are two records."""
    if not _is_work_ref_event(rec, source, header_map):
        return None
    # 0.12 (B 2.3 rule 2): the normalised employee number (yb-2026-012, YB-2026-012 and the full-width spelling are one
    # key), or op:{operator} as received when there is no number. Never the employee_id: a record matched later (after
    # an alias was added) would change its key.
    number = normalize_emp_no(rec.get("emp_no"))
    if number:
        return f"work:{rec['work_ref']}:{number}"
    return f"work:{rec['work_ref']}:op:{rec['operator']}" if rec.get("operator") else None


def _is_work_ref_event(rec: dict, source: str, header_map: dict[str, str]) -> bool:
    return (source == "api" and header_map.get("work_ref") == "work_ref" and bool(rec.get("work_ref"))
            and is_wms_work_ref(rec["work_ref"], rec.get("op")))


def received_work_ref_key(rec: dict, source: str, header_map: dict[str, str]) -> Optional[str]:
    """The key the code before 0.12 stored for the same event: work:{work_ref}:{emp_no or operator} with the string as
    received (only trimmed). Kept as a duplicate check for good (B 2.3 rule 3): an event booked before the release,
    re-pushed as it is, is a duplicate — also one whose emp_no was lower case and has been normalised since."""
    if not _is_work_ref_event(rec, source, header_map):
        return None
    person = rec.get("emp_no") or rec.get("operator")
    return f"work:{rec['work_ref']}:{person}" if person else None


# B 2.3 rule 3, third spelling: the keys built with the person's other numbers (a number retired by a merge,
# employee_number_aliases of plan item 6.8). The table does not exist yet: 6.8 appends a lookup here
# ``lookup(db, normalised number) -> iterable of the same person's other numbers`` and its acceptance test covers it.
OTHER_NUMBER_LOOKUPS: list[Callable[[Session, str], Iterable[str]]] = []


def other_numbers(db: Session, number: Optional[str]) -> set[str]:
    """The same person's other employee numbers (normalised), from the lookups 6.8 registers; empty until then."""
    if not number:
        return set()
    out: set[str] = set()
    for lookup in OTHER_NUMBER_LOOKUPS:
        out.update(n for n in (normalize_emp_no(x) for x in (lookup(db, number) or ())) if n)
    out.discard(number)
    return out


def _key_namespace(namespace: Any) -> str:
    """The namespace part of an idempotency key exactly as build_external_reference writes it."""
    return str(namespace or "generic").strip()[:60] or "generic"


def work_key_prefix(namespace: Any, work_ref: str) -> str:
    """F-I3: '{namespace}:work:{work_ref}:' — what every stored key of one work event starts with (build_external_reference
    of work:{ref}:{the person as sent then}) while the key is not hashed. A work_ref has no ':' after its own format
    (WMS_WORK_REFS), so the rest of such a key is the person part: a number spelling, an operator, or op:{operator}."""
    return f"{_key_namespace(namespace)}:work:{work_ref}:"


def _hashed_key_prefix(namespace: Any) -> str:
    """The start of a key build_external_reference hashed (key longer than 120): '{namespace[:48]}:sha256:'."""
    return f"{_key_namespace(namespace)[:max(1, 120 - 72)]}:sha256:"


# probes (a, b) with a < b by code point that every linguistic collation orders the other way (punctuation, case, dash,
# full width): when one of them fails, a range on external_ref is not a prefix search (F-I3)
_CODEPOINT_PROBES = (("a:z", "a;b"), ("B", "a"), ("a-z", "aa"), ("z", "Ｙ"), ("Z9", "a0"))
_CODEPOINT_ORDER: dict[str, bool] = {}


def external_ref_codepoint_order(db: Session) -> bool:
    """F-I3: does this database compare operation_logs.external_ref by code point — SQLite (BINARY), PostgreSQL with the C /
    POSIX / C.UTF-8 collation? Only then is the range [prefix, prefix with its last ':' → ';') on uq_oplog_source_ref the
    same as "starts with prefix". A linguistic collation (glibc en_US / de_DE, ICU) skips punctuation on the first level,
    so such a range misses most keys of the prefix: then stored_spellings goes through ix_operation_logs_emp_no instead.
    Asked once per database (the column's own collation, else the database default), cached for the process."""
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)   # a Session bound to a Connection: its Engine
    key = engine.url.render_as_string(hide_password=True)
    if key in _CODEPOINT_ORDER:
        return _CODEPOINT_ORDER[key]
    name = bind.dialect.name
    if name == "sqlite":
        ordered = True
    elif name == "postgresql":
        from sqlalchemy import text as _text
        collation = db.execute(_text(
            "SELECT collation_name FROM information_schema.columns WHERE table_name = 'operation_logs' "
            "AND column_name = 'external_ref' AND table_schema = current_schema()")).scalar()
        collate = ' COLLATE "' + str(collation).replace('"', '""') + '"' if collation else ""
        tests = " AND ".join(f"(CAST(:a{i} AS VARCHAR){collate} < CAST(:b{i} AS VARCHAR){collate})"
                             for i in range(len(_CODEPOINT_PROBES)))
        params = {}
        for i, (a, b) in enumerate(_CODEPOINT_PROBES):
            params[f"a{i}"], params[f"b{i}"] = a, b
        ordered = bool(db.execute(_text(f"SELECT {tests}"), params).scalar())
    else:
        ordered = False
    _CODEPOINT_ORDER[key] = ordered
    return ordered


def stored_spellings(db: Session, events: Iterable[tuple[Any, str, str]], source: Optional[str] = None
                     ) -> dict[tuple[str, str], set[str]]:
    """B2-I2 / F-I3: {(work_key_prefix, normalised number): the other spellings of the number stored in keys of THIS work
    event} for every event (namespace, work_ref, normalised number) of a batch. Only the event's own keys are read:
      · keys that are not hashed: the rows whose external_ref starts with '{namespace}:work:{ref}:' (``source``: only that
        source's rows) — the rest of the key is the person as the code then sent it; every such rest that normalises to
        the number (and is not the number itself) is a spelling. This finds the key whatever the row holds today: also an
        old operator-only row nobody has matched yet (emp_no NULL — the residual of B2-I2), and a row HR re-assigned;
      · hashed keys (longer than 120): '{namespace[:48]}:sha256:…' of the rows whose emp_no is the number — their
        emp_no_raw / operator_ref spellings, from which duplicate_keys rebuilds (and hashes) the keys.
    Access path: SQLite and a code-point collation → ranges on uq_oplog_source_ref (source, external_ref); a linguistic
    PostgreSQL collation (external_ref_codepoint_order) → ix_operation_logs_emp_no (the number, or no number) with the
    prefixes as a filter. One query per 200 events (an API push is one record)."""
    wanted: dict[tuple[str, str], tuple[str, str]] = {}   # (prefix, number) → (hashed prefix, number)
    for namespace, work_ref, number in events:
        if number and work_ref:
            wanted[(work_key_prefix(namespace, work_ref), number)] = (_hashed_key_prefix(namespace), number)
    out: dict[tuple[str, str], set[str]] = {k: set() for k in wanted}
    if not wanted:
        return out
    ranged = external_ref_codepoint_order(db)
    items = sorted(wanted.items())
    for start in range(0, len(items), 200):
        chunk = items[start:start + 200]
        prefixes = sorted({p for (p, _n), _h in chunk})
        hashed: dict[str, set[str]] = {}
        for _k, (hp, number) in chunk:
            hashed.setdefault(hp, set()).add(number)
        columns = (OperationLog.external_ref, OperationLog.emp_no, OperationLog.emp_no_raw, OperationLog.operator_ref)
        same_source = [OperationLog.source == source] if source is not None else []
        if ranged:
            # a prefix ending in ':' is the code-point range [prefix, prefix[:-1] + ';'); source repeated in every branch
            # so each one is a range on (source, external_ref)
            branches = [and_(*same_source, OperationLog.external_ref >= p, OperationLog.external_ref < p[:-1] + ";")
                        for p in prefixes]
            branches += [and_(*same_source, OperationLog.external_ref >= hp, OperationLog.external_ref < hp[:-1] + ";",
                              OperationLog.emp_no.in_(sorted(numbers))) for hp, numbers in sorted(hashed.items())]
            stmt = select(*columns).where(or_(*branches))
        else:
            numbers = sorted({n for (_p, n), _h in chunk})
            starts = [OperationLog.external_ref.startswith(p, autoescape=True) for p in prefixes + sorted(hashed)]
            stmt = select(*columns).where(*same_source, or_(OperationLog.emp_no.in_(numbers), OperationLog.emp_no.is_(None)),
                                          or_(*starts))
        for ref, emp_no, raw, operator in db.execute(stmt).all():
            ref = ref or ""
            for (prefix, number), (hp, _n) in chunk:
                if ref.startswith(prefix):
                    spelling = ref[len(prefix):]
                    if spelling and spelling != number and normalize_emp_no(spelling) == number:
                        out[(prefix, number)].add(spelling)
                elif ref.startswith(hp) and emp_no == number:
                    for spelling in (raw, operator):
                        if spelling and spelling != number and normalize_emp_no(spelling) == number:
                            out[(prefix, number)].add(spelling)
    return out


def duplicate_keys(db: Session, rec: dict, source: str, header_map: dict[str, str], namespace: str,
                   spellings: Optional[dict[tuple[str, str], set[str]]] = None) -> list[str]:
    """Every stored external_ref that means "this event is booked already", besides the new key itself: the key with the
    string as received (before 0.12), the keys with every other spelling of the normalised number stored in this event's
    keys (B2-I2: an event booked before 0.12 as yb-2026-012 and re-pushed after 2.1 / 2.2 as YB-2026-012 — also when that
    old row was operator-only and is still without a person, F-I3), and the keys with the person's other numbers (6.8
    hook). Permanent, not a transition rule. ``spellings``: stored_spellings() of the batch, computed once by the caller
    (else read here)."""
    keys: list[str] = []
    received = received_work_ref_key(rec, source, header_map)
    if received:
        keys.append(received)
    if _is_work_ref_event(rec, source, header_map):
        number = normalize_emp_no(rec.get("emp_no"))
        if number:
            event = (work_key_prefix(namespace, rec["work_ref"]), number)
            known = spellings.get(event) if spellings is not None and event in spellings else None
            if known is None:
                known = stored_spellings(db, [(namespace, rec["work_ref"], number)], source).get(event, set())
            variants = set(known)
            operator = str(rec.get("operator") or "").strip()
            if operator and normalize_emp_no(operator) == number:
                variants.add(operator)   # an operator-only row of the old code: its key was work:{ref}:{operator}
            variants.discard(number)
            keys.extend(f"work:{rec['work_ref']}:{s}" for s in sorted(variants))
        keys.extend(f"work:{rec['work_ref']}:{n}" for n in sorted(other_numbers(db, number)))
    out: list[str] = []
    for key in (build_external_reference(namespace, key) for key in keys):
        if key and key not in out:
            out.append(key)
    return out


def build_external_reference(namespace: str, external_ref: Any, *, max_length: int = 120) -> Optional[str]:
    """Create a stable, warehouse-qualified idempotency key within the DB column limit."""
    raw = str(external_ref or "").strip()
    if not raw:
        return None
    ns = str(namespace or "generic").strip()[:60] or "generic"
    candidate = f"{ns}:{raw}"
    if len(candidate) <= max_length:
        return candidate
    prefix = ns[:max(1, max_length - 72)]
    return f"{prefix}:sha256:{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


# ── 匹配 ─────────────────────────────────────────────────────────────────
# (a) Our WMS's action names → operation code (docs/逆向处理与售后维修专项方案.md 4.0): looked up first, case-insensitive,
# before exact code (b), exact name (c) and — last resort — keyword substring (d). A keyword never overrides (a)–(c).
# Only for records from our WMS and for ret_* / vas_* events: any other source maps as before (Matcher.op_type).
WMS_ACTION_CODES: dict[str, str] = {
    # ledger actions that already landed on these codes (before through a keyword): unchanged, now explicit
    "putaway": "PUT", "pick": "PICK", "ship": "OUT", "return": "RET", "count": "INV", "count_adjust": "INV",
    "transload_receive": "RECV",
    # value-added services, one event per completion (6.2 #11). Relabel stays on LABEL for existing packages (their
    # prices and piece rates are set there); the returns flow's relabel is ret_relabel → RELABEL.
    "vas_relabel": "LABEL", "vas_label": "LABEL", "vas_kitting": "VAS_KITTING", "vas_dekitting": "VAS_DEKITTING",
    "vas_photo": "VAS_PHOTO", "vas_inspection": "VAS_INSPECTION", "vas_repack": "VAS_REPACK",
    # stock legs of an older WMS: ingest reads them leg-aware first (VAS_STOCK_LEGS); a re-match of a stored row
    # resolves them as before (both relabel legs were on LABEL, the kitting legs on nothing)
    "vas_relabel_in": "LABEL", "vas_relabel_out": "LABEL",
    # per-unit returns / repair steps (contract C1: one event per completed step per unit, qty 1)
    "ret_receipt": "RET_RECEIPT", "ret_unknown": "RET_UNKNOWN", "ret_inspect": "RET_INSPECT", "ret_grade": "RET_GRADE",
    "ret_photo": "RET_PHOTO", "ret_video": "RET_VIDEO", "ret_battery": "BATT", "ret_destroy": "DESTROY",
    "ret_relabel": "RELABEL", "ret_repack": "REPACK", "ret_clean": "CLEAN", "ret_test": "REP_TEST",
    # the same steps under return_* names: no longer all on RET through the keyword 'return'
    "return_receive": "RET_RECEIPT", "return_receipt": "RET_RECEIPT", "return_unknown": "RET_UNKNOWN",
    "return_inspect": "RET_INSPECT", "return_inspection": "RET_INSPECT", "return_grade": "RET_GRADE",
    "return_photo": "RET_PHOTO", "return_video": "RET_VIDEO", "return_battery": "BATT", "return_destroy": "DESTROY",
    "return_relabel": "RELABEL", "return_repack": "REPACK", "return_clean": "CLEAN", "return_test": "REP_TEST",
}
# WMS ledger actions that are a stock movement, not work: they stay unrecorded as before even though a new code now has
# the same spelling. 'destroy' is the WMS stock write-off (库存报废出库, with the client's approval number); the returns
# destruction step is ret_destroy → DESTROY — counting both would bill one unit twice. Exact (lower-case) spelling only:
# a file whose column says DESTROY still matches the code. Another source's 'destroy' keeps what it took before the round
# (a type HR had created, e.g. with code DESTROY); it never reaches the seeded DESTROY row (Matcher.op_type).
WMS_NOT_WORK_ACTIONS: dict[str, str] = {
    "destroy": "WMS 库存报废出库是库存动作，不计件；退货件销毁按 ret_destroy（DESTROY）计",
}
# Actions of our WMS that map to a code only for records dated on or after an effective date (C§3.5: a mapping changes
# what already-priced packages see, so it switches by date; records before it stay as they were, nothing is
# back-filled). 0.14: receipt → RECV, from SystemSetting RECEIPT_RECV_FROM_KEY (default: the release date, written by
# database._migrate_operation_emp_no on the first start, else on first use). These RECV rows are employee piece rows
# for pay only (OperationLog.pay_only): never an invoice-draft line, no verification cases — receiving is billed
# through the INB_* billing units of 3.2. The other actions of C§3.5 (ship, count_adjust, task_*, new ones) stay in 3.3.
RECEIPT_RECV_FROM_KEY = "ops_receipt_recv_from"
DATED_WMS_ACTION_CODES: dict[str, tuple[str, str]] = {"receipt": ("RECV", RECEIPT_RECV_FROM_KEY)}
PAY_ONLY_WMS_ACTIONS = frozenset({"receipt"})


def dated_action_from(db: Session, key: str, *, create: bool = True) -> date:
    """The effective date stored under ``key`` (JSON "YYYY-MM-DD"). Nothing stored: today (Europe/Berlin), written once
    (the release date) unless ``create`` is False."""
    from backend.models.system_setting import SystemSetting
    from backend.services.access import business_date
    row = db.get(SystemSetting, key)
    if row is not None:
        try:
            return date.fromisoformat(str(json.loads(row.value)))
        except (TypeError, ValueError):
            pass
    day = business_date()
    if create and row is None:
        from sqlalchemy.exc import IntegrityError
        try:
            with db.begin_nested():
                db.add(SystemSetting(key=key, value=json.dumps(day.isoformat()), updated_by="system（上线日）"))
                db.flush()
        except IntegrityError:   # another request wrote it first: take that one
            stored = db.get(SystemSetting, key)
            if stored is not None:
                return dated_action_from(db, key, create=False)
    return day


def receipt_recv_from(db: Session, *, create: bool = True) -> date:
    """From which work date a WMS receipt becomes a RECV piece row for pay (0.14)."""
    return dated_action_from(db, RECEIPT_RECV_FROM_KEY, create=create)


def billable_operation_condition():
    """SQL condition for the invoice draft's operation rows: leaves out the pay-only rows (0.14 receipt → RECV). The
    invoice draft (routers/finance.build_invoice_lines) should add it to its OperationLog query; until then these rows
    have no verification case, so the billing gate never lets them in either."""
    return OperationLog.pay_only.is_not(True)


# namespaces of our WMS's work events: a guess by keyword would put them on the wrong code (vas_relabel → LABEL through
# 'label' was the reason for the map), so an unmapped one stays unmatched for a person to look at
WMS_EVENT_PREFIXES = ("ret_", "vas_")
# The codes added with the returns / after-sales repair round (方案 4.1 / 8.2 H3; seed OPERATION_TYPES — only appended,
# no existing code was changed). A source that is not our WMS must map every text exactly as before they existed (an
# existing customer file must never move to a new, still unpriced code): the rows the seed inserted for them only take a
# text that none of the other types takes (Matcher.op_type). Only the seed's own rows: a type HR created with one of these
# codes before the round (priced, with its own names — the seed then skipped the code) is an earlier type like any other.
RETURNS_CODES = frozenset({
    "RET_RECEIPT", "RET_UNKNOWN", "RET_INSPECT", "RET_GRADE", "RET_PHOTO", "RET_VIDEO", "REP_TEST", "REP_DIAG", "REP_LABOR",
    "REP_PARTS", "REP_SAFETY", "DATA_WIPE", "MEDIA_DESTROY", "RELABEL", "REPACK", "CLEAN", "RTV", "LIQ_PREP", "DESTROY",
    "BATT", "STORE_RET",
})
# SystemSetting key: JSON list of the ids of the operation types with a RETURNS_CODES code that the seed itself inserted
# (seed_operation_types writes it; derived once for a database the returns seed ran on before the key existed)
RETURNS_SEED_KEY = "op_types_returns_seeded_ids"
# the seed inserts every code missing at its run in one flush: its rows' creation times lie this close together
SEED_BATCH_GAP = timedelta(seconds=60)
# Matcher system of our own by-code input (station barcode scan, container sync): an exact code is taken as that code
INTERNAL_SYSTEM = "*"


def _keywords(t: OperationType) -> list[str]:
    return [kw for kw in (k.strip().lower() for k in (t.keywords or "").split(",")) if kw]


def _returns_seed_definitions() -> list[dict]:
    from backend.seed.init_data import OPERATION_TYPES   # late: the seed module imports this one
    return [d for d in OPERATION_TYPES if d["code"] in RETURNS_CODES]


def _as_seeded(t: OperationType, d: dict) -> bool:
    """Is the row still exactly what the seed inserts for its code: code, names, category, unit, no client, prices 0."""
    return (t.code == d["code"] and t.name == d["name"] and (t.name_de or None) == d.get("name_de")
            and t.category == d.get("category", "other") and t.unit == d.get("unit", "件")
            and not t.client and not d.get("client")
            and not float(t.piece_rate or 0) and not float(t.client_rate or 0))


def _seed_date(times: Iterable[Optional[datetime]]) -> Optional[datetime]:
    """When the seed inserted its rows, from the creation times of the rows with a returns code: it inserts every code
    missing at its run in one flush (HR creates types one at a time), so the start of the largest group of times lying
    within SEED_BATCH_GAP of each other; of equally large groups the latest one. None when no time is known."""
    times = sorted(x for x in times if x is not None)
    if not times:
        return None
    groups = [[times[0]]]
    for x in times[1:]:
        if x - groups[-1][-1] <= SEED_BATCH_GAP:
            groups[-1].append(x)
        else:
            groups.append([x])
    return max(enumerate(groups), key=lambda g: (len(g[1]), g[0]))[1][0]


def derive_returns_seed_ids(db: Session, definitions: Optional[list[dict]] = None) -> set[int]:
    """The rows with a returns code that the seed itself inserted, for a database without the RETURNS_SEED_KEY record
    (the returns seed ran before it was kept). A row counts only if it is still exactly as seeded (_as_seeded: code, name,
    name_de, category, unit, no client, prices 0) and no operation record that uses it was created before the seed date
    (_seed_date; when no creation time is known, the first two rules alone). A row created at or after the seed date
    existed only from then on: an older record that uses it was linked later (「重新匹配」), not a sign of an earlier type.
    Anything else — a type HR created with that code before the round, or customised since — stays in the earlier
    matching. Read-only."""
    defs = {d["code"]: d for d in (definitions if definitions is not None else _returns_seed_definitions())
            if d["code"] in RETURNS_CODES}
    rows = db.scalars(select(OperationType).where(OperationType.code.in_(list(defs)))).all() if defs else []
    candidates = [t for t in rows if _as_seeded(t, defs[t.code])]
    seed_date = _seed_date(t.created_at for t in rows)
    if not candidates or seed_date is None:
        return {t.id for t in candidates}
    older = [t.id for t in candidates if t.created_at is None or t.created_at < seed_date]
    used_before = set(db.scalars(select(OperationLog.op_type_id).where(
        OperationLog.op_type_id.in_(older), OperationLog.created_at < seed_date).distinct()).all()) if older else set()
    return {t.id for t in candidates if t.id not in used_before}


def returns_seed_ids(db: Session) -> set[int]:
    """The ids of the rows the seed inserted for the returns codes: the seed's record (RETURNS_SEED_KEY), or — not
    seeded with it yet — derived the same way the seed derives it once (derive_returns_seed_ids)."""
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, RETURNS_SEED_KEY)
    if row is not None:
        try:
            return {int(i) for i in json.loads(row.value or "[]")}
        except (TypeError, ValueError):
            pass
    return derive_returns_seed_ids(db)


def _employed_on(emp: Employee, day: date) -> bool:
    """作业日有用工关系 for a candidate suggestion: the employment covers the day (join date on or before it, no leave
    date before it); a record without a leave date must be active (an inactive one without a date is not suggested)."""
    if emp.join_date is not None and emp.join_date > day:
        return False
    if emp.leave_date is not None:
        return emp.leave_date >= day
    return (emp.status or "") == "active"


def _at_site(db: Session, emp: Employee, day: date, code: str) -> bool:
    """当天在这个现场: home or secondary warehouse, or a placement at the site covering the day (the same people the
    ingest admits, operations._placement_windows; a cancelled placement never counts)."""
    if (emp.primary_warehouse or "").strip().upper() == code:
        return True
    try:
        secondary = json.loads(emp.secondary_warehouses or "[]")
    except (TypeError, ValueError):
        secondary = []
    if isinstance(secondary, list) and code in {str(c).strip().upper() for c in secondary if c}:
        return True
    from backend.models.domain import WorkAssignment
    return db.scalar(select(WorkAssignment.id).where(
        WorkAssignment.employee_id == emp.id, func.upper(WorkAssignment.warehouse_code) == code,
        WorkAssignment.status.in_(("planned", "active", "completed")), WorkAssignment.effective_from <= day,
        or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= day)).limit(1)) is not None


class Matcher:
    """Per-batch cache for employee / operation-type resolution.

    Operation type (方案 4.0; money rule: an existing customer's file maps exactly as before the returns codes):
    · a WMS stock action (WMS_NOT_WORK_ACTIONS) from our WMS → nothing; from any other source it takes only what the
      earlier matching takes (a type from before the round, e.g. one HR had created with code DESTROY), never a seeded row;
    · our WMS (an ingest source with system 'wms', or one a paired WmsInstance pushes with — pairing creates it with
      system 'generic') and every ret_* / vas_* event (our WMS's namespaces): a type of the record's own client that the
      earlier matching picks stays that client's (not for ret_*: one step of one unit must never land on a client's
      per-return type); else (a) the action map WMS_ACTION_CODES → (b) exact code → (c) exact name → (d) keyword, never for
      a mapped action or a ret_* / vas_* event;
    · every other source (files, other systems' pushes): the earlier matching — exact code → exact name → first keyword
      hit — over every type except the rows the seed inserted for RETURNS_CODES (returns_seed_ids), i.e. the same result
      as before; only a text none of them takes may reach one of those rows (code → name → keyword). A type HR had created
      with a returns code before the round is an earlier type. Our own by-code input (system '*') takes an exact code of
      any type.
    Clients, at every step: the record's own client's types, then generic types (no client), and another client's type
    only when neither matches (first hit, as before) — another customer's type never beats a generic one. Our WMS / the
    returns codes: the longest matching keyword within that tier ('relabeling' → RELABEL by 'relabel', not LABEL by
    'label'); the earlier matching keeps its first hit."""

    def __init__(self, db: Session, system: str = "generic", operator_mapping: Optional[dict[str, Any]] = None, *,
                 shared: Optional[dict] = None):
        """shared (F-I3): a dict the caller hands every Matcher of one request (operations.rematch_logs makes one per
        source): the employee-wide indexes (names, number spellings) are then read once per request, not per Matcher."""
        self.db = db
        self.system = system
        self.operator_mapping = normalize_operator_mapping(operator_mapping)
        self._shared: dict = shared if shared is not None else {}
        self._emp_cache: dict[tuple, Optional[Employee]] = {}
        self.op_types = db.scalars(select(OperationType).where(OperationType.is_active == True)  # noqa: E712
                                   .order_by(OperationType.id)).all()
        # only the seed's own rows are new to a customer file (a deleted row's id taken by another type: not one of them)
        seeded = returns_seed_ids(db)
        new = {t.id for t in self.op_types if t.id in seeded and (t.code or "").upper() in RETURNS_CODES}
        self._earlier_types = [t for t in self.op_types if t.id not in new]
        self._returns_types = [t for t in self.op_types if t.id in new]
        self._wms_sources: dict[int, bool] = {}
        # self._shared["number_spellings"]: normalised number → ids of non-normalised numbers; ["names"]: normalised
        # name → employee ids — each read on first use only (F-I3)
        self._candidates: dict[tuple, list[Employee]] = {}
        self._dated_from: dict[str, date] = {}

    def _by_number(self, number: Optional[str], raw: Optional[str] = None) -> Optional[Employee]:
        """The employee with this (normalised) number: the number exactly as received first (an old record of a
        non-normalised number), then the normalised number, then a unique employee whose stored number normalises to it
        (employees.emp_no not cleaned up yet — the spelling list of services/emp_no)."""
        if not number:
            return None
        db = self.db
        if raw and raw != number:
            emp = db.scalar(select(Employee).where(Employee.emp_no == raw))
            if emp is not None:
                return emp
        emp = db.scalar(select(Employee).where(Employee.emp_no == number))
        if emp is not None:
            return emp
        spellings = self._shared.get("number_spellings")
        if spellings is None:
            spellings = self._shared["number_spellings"] = {}
            for emp_id, stored in db.execute(select(Employee.id, Employee.emp_no)).all():
                normalized = normalize_emp_no(stored)
                if normalized and normalized != stored:
                    spellings.setdefault(normalized, []).append(emp_id)
        ids = spellings.get(number, [])
        return db.get(Employee, ids[0]) if len(ids) == 1 else None

    def employee(self, emp_no: Optional[str], operator: Optional[str], work_date: Optional[date] = None) -> Optional[Employee]:
        """work_date: the day of the event (default today, Europe/Berlin). An operator alias stands for its person only up
        to its valid_until (set to the last day when the employment ends, 实施总计划 0.5 / 0.12): for a later event the
        alias is not used, and the emp_no fallback does not hand the event to that same leaver either — the record stays
        「员工未识别」 for a person to resolve.

        0.12 (B 2.8): the number is normalised (normalize_emp_no) before it is looked up; a new-format number with a wrong
        check digit is nobody's (emp_no_problem). Then the source's operator mapping and operator aliases (external
        account IDs only), then an operator that is itself an employee number. There is no name fallback any more: a name
        only gives HR candidate suggestions (name_candidates), HR attaches the one record."""
        from backend.services.access import business_date
        day = work_date or business_date()
        raw = str(emp_no).strip() if emp_no not in (None, "") else None
        number = normalize_emp_no(raw)
        key = (raw, operator, day)
        if key in self._emp_cache:
            return self._emp_cache[key]
        db, emp = self.db, None
        # B2-I4: a source mapping key or an alias that is an employee's name (made before 0.12; new ones are refused) is
        # never used — a namesake's record would go to that person silently (H03). The record stays unmatched with
        # candidate suggestions; HR finds these aliases by is_name (list_aliases) and in name_aliases(). F-I3: the names
        # are read only when a mapping key or an alias actually matched the operator (our WMS sends an operator — its
        # account id — with every record), not for every push.
        mapped_emp_no = self.operator_mapping.get(str(operator or "").strip().casefold())
        if mapped_emp_no is not None and operator and self.is_employee_name(operator):
            mapped_emp_no = None
        if mapped_emp_no is not None:
            emp = self._by_number(mapped_emp_no)
            self._emp_cache[key] = emp
            return emp
        if number and emp_no_problem(number):
            self._emp_cache[key] = None
            return None
        if number:
            emp = self._by_number(number, raw)
        if emp is None and operator:
            aliases = db.scalars(select(OperatorAlias).where(
                OperatorAlias.alias == operator, OperatorAlias.system.in_([self.system, "*"])
            ).order_by(OperatorAlias.system.desc(), OperatorAlias.id)).all()
            if aliases and self.is_employee_name(operator):
                aliases = []
            ended = {a.employee_id for a in aliases if a.valid_until is not None and a.valid_until < day}
            alias = next((a for a in aliases if a.valid_until is None or a.valid_until >= day), None)
            if alias:
                emp = db.get(Employee, alias.employee_id)
            if emp is None:
                op_number = normalize_emp_no(operator)
                if op_number and not emp_no_problem(op_number):
                    emp = self._by_number(op_number, str(operator).strip())
            if emp is not None and alias is None and emp.id in ended:
                emp = None
        self._emp_cache[key] = emp
        return emp

    def person_issue(self, emp_no: Optional[str], operator: Optional[str], work_date: Optional[date] = None,
                     warehouse_code: Optional[str] = None) -> str:
        """Why employee() found nobody, in Chinese, for match_issue: a wrong check digit, or 员工未识别 with the number of
        candidate suggestions HR can confirm."""
        number = normalize_emp_no(emp_no)
        problem = emp_no_problem(number) if number else None
        label = operator or emp_no or "-"
        if problem:
            return f"{problem}: {emp_no}"
        n = len(self.name_candidates(operator, work_date, warehouse_code)) if operator else 0
        hint = f"（{n} 个同名候选人，请 HR 在「作业记录 › 系统对接 › 待确认的人」确认）" if n else ""
        if operator and self.db.scalar(select(OperatorAlias.id).where(
                OperatorAlias.alias == operator, OperatorAlias.system.in_([self.system, "*"])).limit(1)) is not None \
                and self.is_employee_name(operator):
            hint += "（别名是员工姓名，已不再用来认人：请在别名列表里改成外部账号或删掉）"
        return f"员工未识别: {label}{hint}"

    def _name_index(self) -> dict[str, list[int]]:
        """normalised name → employee ids (every employee record), read on first use, once per batch — once per request
        when the caller shares the cache (shared)."""
        names = self._shared.get("names")
        if names is None:
            names = self._shared["names"] = {}
            for emp_id, emp_name in self.db.execute(select(Employee.id, Employee.name)).all():
                if normalize_name(emp_name):
                    names.setdefault(normalize_name(emp_name), []).append(emp_id)
        return names

    def is_employee_name(self, text: Optional[str]) -> bool:
        """Is this text (an operator, an alias) any employee's normalised name (services/emp_no.normalize_name)."""
        key_name = normalize_name(text)
        return bool(key_name) and key_name in self._name_index()

    def name_candidates(self, name: Optional[str], work_date: Optional[date],
                        warehouse_code: Optional[str] = None) -> list[Employee]:
        """Candidate suggestions for a record that names a person (B 2.8 rule 3): same normalised name, employed on the
        work date (join date on or before it, no leave date before it), and at the record's site that day (home or
        secondary warehouse, or a placement there covering the day — the people the ingest admits). Only a suggestion:
        nothing is matched by it; HR confirms the one record (operations.assign_log_employee) and no alias is made."""
        key_name = normalize_name(name)
        if not key_name:
            return []
        from backend.services.access import business_date
        day = work_date or business_date()
        code = (warehouse_code or "").strip().upper() or None
        cache_key = (key_name, day, code)
        if cache_key in self._candidates:
            return self._candidates[cache_key]
        out = []
        for emp_id in self._name_index().get(key_name, []):
            emp = self.db.get(Employee, emp_id)
            if emp is not None and _employed_on(emp, day) and (code is None or _at_site(self.db, emp, day, code)):
                out.append(emp)
        self._candidates[cache_key] = out
        return out

    def is_wms_source(self, ingest_source_id: Optional[int] = None) -> bool:
        """Do these records come from our WMS: system 'wms', or the ingest source a paired WmsInstance pushes with."""
        if (self.system or "").strip().lower() == "wms":
            return True
        if not ingest_source_id:
            return False
        if ingest_source_id not in self._wms_sources:
            from backend.models.wms_link import WmsInstance
            self._wms_sources[ingest_source_id] = self.db.scalar(
                select(WmsInstance.id).where(WmsInstance.ingest_source_id == ingest_source_id).limit(1)) is not None
        return self._wms_sources[ingest_source_id]

    def _wms_path(self, s: str, ingest_source_id: Optional[int]) -> bool:
        return s.startswith(WMS_EVENT_PREFIXES) or self.is_wms_source(ingest_source_id)

    @staticmethod
    def _tiers(types: list[OperationType], client: Optional[str]) -> tuple[list, list, list]:
        """(the record's own client's types, generic types, other clients' types), each in id order."""
        c = (client or "").lower()
        own = [t for t in types if c and t.client and t.client.lower() == c]
        generic = [t for t in types if not t.client]
        other = [t for t in types if t.client and not (c and t.client.lower() == c)]
        return own, generic, other

    @staticmethod
    def _exact(s: str, tiers: tuple[list, list, list]) -> Optional[OperationType]:
        for tier in tiers:
            for t in tier:
                if t.code.lower() == s:
                    return t
        for tier in tiers:
            for t in tier:
                if t.name.lower() == s or (t.name_de and t.name_de.lower() == s):
                    return t
        return None

    @staticmethod
    def _keyword(s: str, tiers: tuple[list, list, list], longest: bool) -> Optional[OperationType]:
        """Own client's types, else generic ones (the longest keyword within the tier, or the first hit), else another
        client's (first hit, as before)."""
        own, generic, other = tiers
        for tier, pick_longest in ((own, longest), (generic, longest), (other, False)):
            hits = [(kw, t) for t in tier for kw in _keywords(t) if kw in s]
            if hits:
                return max(hits, key=lambda h: len(h[0]))[1] if pick_longest else hits[0][1]
        return None

    def _earlier(self, s: str, client: Optional[str]) -> Optional[OperationType]:
        """The matching from before the returns codes: exact code → exact name → first keyword hit, without them."""
        tiers = self._tiers(self._earlier_types, client)
        return self._exact(s, tiers) or self._keyword(s, tiers, longest=False)

    def dated_code(self, s: str, work_date: Optional[date]) -> Optional[str]:
        """The code of a dated WMS action (DATED_WMS_ACTION_CODES) for a record of ``work_date``, or None — also without
        a work date, and for a record dated before the action's effective date (it stays as it was)."""
        entry = DATED_WMS_ACTION_CODES.get(s)
        if entry is None or work_date is None:
            return None
        code, key = entry
        if key not in self._dated_from:
            self._dated_from[key] = dated_action_from(self.db, key)
        return code if work_date >= self._dated_from[key] else None

    def pay_only_action(self, op: Optional[str], ingest_source_id: Optional[int], work_date: Optional[date]) -> bool:
        """Is this our WMS's receipt from its effective date on (0.14): a RECV piece row for pay only."""
        s = (op or "").strip().lower()
        return (s in PAY_ONLY_WMS_ACTIONS and self._wms_path(s, ingest_source_id)
                and self.dated_code(s, work_date) is not None)

    def op_type(self, op: Optional[str], client: Optional[str] = None,
                ingest_source_id: Optional[int] = None, work_date: Optional[date] = None) -> Optional[OperationType]:
        """Resolve an op text (see the class docstring for the order). ingest_source_id: the record's source, to know
        whether it is our WMS. work_date: the record's day, for the dated actions (DATED_WMS_ACTION_CODES; without it
        they map as before)."""
        if not op:
            return None
        raw = op.strip()
        stock_action = raw in WMS_NOT_WORK_ACTIONS
        s = raw.lower()
        if not self._wms_path(s, ingest_source_id):
            if self.system == INTERNAL_SYSTEM and not stock_action:
                exact = next((t for t in self.op_types if t.code.lower() == s), None)
                if exact is not None:
                    return exact
            earlier = self._earlier(s, client)
            if earlier is not None or stock_action:   # a stock action keeps only what it took before the round
                return earlier
            tiers = self._tiers(self._returns_types, client)
            return self._exact(s, tiers) or self._keyword(s, tiers, longest=True)
        if stock_action:
            return None
        if client and not s.startswith("ret_"):
            earlier = self._earlier(s, client)
            if earlier is not None and earlier.client and earlier.client.lower() == client.lower():
                return earlier
        tiers = self._tiers(self.op_types, client)
        mapped = WMS_ACTION_CODES.get(s) or self.dated_code(s, work_date)
        if mapped:
            t = next((t for t in self.op_types if t.code.upper() == mapped), None)
            if t is not None and (not t.client or (client and t.client.lower() == client.lower())):
                return t
        exact = self._exact(s, tiers)
        if exact is not None or mapped or s.startswith(WMS_EVENT_PREFIXES):
            return exact
        return self._keyword(s, tiers, longest=True)

    def unmatched_reason(self, op: Optional[str], ingest_source_id: Optional[int] = None,
                         work_date: Optional[date] = None) -> str:
        """Why op_type found nothing, in Chinese, for the record's match_issue."""
        raw = (op or "").strip()
        if raw in WMS_NOT_WORK_ACTIONS:
            return WMS_NOT_WORK_ACTIONS[raw]
        s = raw.lower()
        if self._wms_path(s, ingest_source_id):
            mapped = WMS_ACTION_CODES.get(s) or self.dated_code(s, work_date)
            if mapped:
                return f"WMS 动作 {raw} 对应作业类型 {mapped}，但它不存在、已停用或属于别的客户：请在作业类型里检查 {mapped}"
            if s.startswith(WMS_EVENT_PREFIXES):
                return f"WMS 动作 {raw} 没有对应的作业类型：请建同名代码的作业类型，或联系 IT 加映射"
        return f"作业类型未识别: {raw or '-'}"


def name_aliases(db: Session, shared: Optional[dict] = None) -> list[dict]:
    """B2-I4: the operator aliases (made before 0.12) that are an employee's name. Matcher.employee no longer uses them;
    HR converts each to an external account ID or deletes it (they are flagged is_name in the alias list too). shared:
    the request's Matcher cache (F-I3) — its name index is used when a matcher already read it."""
    if shared is not None and shared.get("names") is not None:
        names = set(shared["names"])
    else:
        names = {normalize_name(n) for n in db.scalars(select(Employee.name)).all() if normalize_name(n)}
    return [{"id": a.id, "system": a.system, "alias": a.alias, "employee_id": a.employee_id}
            for a in db.scalars(select(OperatorAlias).order_by(OperatorAlias.id)).all() if normalize_name(a.alias) in names]


def next_op_no(db: Session) -> str:
    return next_sequence_no(db, OperationLog, OperationLog.op_no, make_prefix("OP"), width=6)


def apply_match(log: OperationLog, matcher: Matcher) -> None:
    """(Re)resolve employee and operation type; set status/match_issue accordingly. The person by the number as received
    (emp_no_raw; a row from before 0.12: its old emp_no), normalised by the matcher; emp_no then holds the person's
    normalised number. A WMS receipt from its effective date on becomes RECV for pay only (pay_only, 0.14)."""
    issues = []
    if log.employee_id is None:
        received = log.emp_no_raw or log.emp_no
        emp = matcher.employee(received, log.operator_ref, log.work_date)
        if emp:
            log.employee_id, log.emp_no, log.emp_name, log.supplier_id = (emp.id, normalize_emp_no(emp.emp_no), emp.name,
                                                                          emp.supplier_id)
        else:
            issues.append(matcher.person_issue(received, log.operator_ref, log.work_date, log.warehouse_code))
    if log.op_type_id is None:
        action = log.op_code or log.op_label
        ot = matcher.op_type(action, log.client, log.ingest_source_id, log.work_date)
        if ot:
            if ot.code == DATED_WMS_ACTION_CODES["receipt"][0] and matcher.pay_only_action(action, log.ingest_source_id,
                                                                                          log.work_date):
                log.pay_only = True
            log.op_type_id, log.op_code = ot.id, ot.code
            log.client = log.client or ot.client
        else:
            issues.append(matcher.unmatched_reason(log.op_label or log.op_code, log.ingest_source_id, log.work_date))
    if issues:
        log.status = "unmatched"
        log.match_issue = "; ".join(issues)[:200]
    elif log.status == "unmatched":
        log.status = "pending"
        log.match_issue = None


def ensure_operation_verification_cases(
    db: Session, log: OperationLog, *, created_by: Optional[int] = None
) -> int:
    """Create immutable worker/client/employer cases for matched piece/hour operation data. Werk / Dienst records get no
    client side (client_status not_applicable, 0.8): the client never confirms named per-person work there."""
    if not log.id or not log.employee_id or not log.op_type_id or not log.warehouse_code:
        return 0
    if log.pay_only:   # 0.14 receipt → RECV: pay only — no client, worker or employer case, so never billed
        return 0
    from backend.services.verification_cases import operation_client_status
    employee = db.get(Employee, log.employee_id)
    op_type = db.get(OperationType, log.op_type_id)
    if employee is None or op_type is None:
        return 0

    kinds = []
    if float(log.qty or 0) > 0 or float(log.hours or 0) <= 0:
        kinds.append("piece")
    if float(log.hours or 0) > 0:
        kinds.append("time")

    existing_rows = db.scalars(select(VerificationCase).where(
        VerificationCase.reference_type == "operation",
        VerificationCase.reference_id == log.id,
        VerificationCase.kind.in_(kinds),
    ).order_by(VerificationCase.kind, VerificationCase.revision_no.desc(), VerificationCase.id.desc())).all()
    latest: dict[str, VerificationCase] = {}
    for case in existing_rows:
        latest.setdefault(case.kind, case)

    snapshot = {
        "source_no": log.op_no,
        "source_event_id": log.source_event_id or log.external_ref,
        "task_ref": log.ref_no,
        "operation": op_type.name,
        "reported_qty": float(log.qty or 0),
        "reported_hours": float(log.hours or 0),
        "unit": op_type.unit,
        "error_qty": float(log.error_qty or 0),
        "reported_start_time": log.start_time,
        "reported_end_time": log.end_time,
        "work_package_id": log.work_package_id,
        "work_assignment_id": log.work_assignment_id,
        "work_date": log.work_date.isoformat(),
        "warehouse_code": log.warehouse_code,
        "client_name": log.client,
        "employee_id": employee.id,
        "emp_no": employee.emp_no,
        "biz_line": employee.biz_line,
        "supplier_id": employee.supplier_id,
    }
    created = []
    client_status = operation_client_status(db, log)
    for kind in kinds:
        previous = latest.get(kind)
        same_scope = previous and (
            previous.employee_id == employee.id
            and previous.supplier_id == employee.supplier_id
            and previous.biz_line == employee.biz_line
            and previous.warehouse_code == log.warehouse_code
            and previous.client_name == log.client
            and previous.work_date == log.work_date
            and previous.work_package_id == log.work_package_id
            and previous.work_assignment_id == log.work_assignment_id
        )
        if previous and same_scope and (previous.source_snapshot or {}) == snapshot:
            continue
        revision_no = previous.revision_no + 1 if previous else 1
        case_no = f"VFY-{log.work_date:%Y%m%d}-O{log.id}-{kind.upper()}-R{revision_no}"
        created.append(VerificationCase(
            case_no=case_no,
            reference_type="operation",
            reference_id=log.id,
            kind=kind,
            revision_no=revision_no,
            supersedes_id=previous.id if previous else None,
            employee_id=employee.id,
            emp_no=employee.emp_no,
            emp_name=employee.name,
            supplier_id=employee.supplier_id,
            biz_line=employee.biz_line,
            warehouse_code=log.warehouse_code,
            work_package_id=log.work_package_id,
            work_assignment_id=log.work_assignment_id,
            client_name=log.client,
            work_date=log.work_date,
            source_system=log.source_system or log.source,
            source_event_id=(log.source_event_id or log.external_ref or log.op_no)[:120],
            source_snapshot=snapshot,
            client_status=client_status,
            created_by=created_by,
        ))
    if created:
        db.add_all(created)
        db.flush()
    return len(created)

def _covers(window: tuple, day: date) -> bool:
    start, until = window[0], window[1]
    return start <= day and (until is None or until >= day)


def _placed_on(windows: Optional[dict[int, list[tuple]]], employee_id: int, day: date) -> bool:
    """Whether one of the person's placement windows ((from, until[, assignment id, package id])) covers the day."""
    return any(_covers(w, day) for w in (windows or {}).get(employee_id, ()))


def site_of_the_day(db: Session, employee_id: Optional[int], day: Optional[date], code: Optional[str]) -> bool:
    """B2-P12 / plan 2.6: was ``code`` this person's site on ``day`` by services/sites.match_sites — before the switch
    「只凭驻场进场」 (or a day before its effective date) home + secondary + planned / active placements + the warehouse of
    that day's contract (a record from before a transfer still belongs there); from the switch on sites_on."""
    code = (code or "").strip().upper()
    if not employee_id or day is None or not code:
        return False
    from backend.services.sites import match_sites
    employee = db.get(Employee, employee_id)
    return employee is not None and code in match_sites(db, employee, day)


def source_home(db: Session, employee_id: Optional[int], code: Optional[str]) -> bool:
    """F-I1: is ``code`` (an ingest source's warehouse) this person's current primary or secondary warehouse — the people
    operations.ingest admits for that source without a placement (its allowed_employee_ids, the same SQL)."""
    code = (code or "").strip().upper()
    if not employee_id or not code:
        return False
    return db.scalar(select(Employee.id).where(Employee.id == employee_id, or_(
        Employee.primary_warehouse == code, Employee.secondary_warehouses.like(f'%"{code}"%')))) is not None


def placement_link(windows: Optional[dict[int, list[tuple]]], employee_id: int, day: date, *, home: bool,
                   site_packages: Optional[list[tuple]] = None) -> Optional[tuple[int, int]]:
    """(work assignment id, work package id) a pushed record of this person on this day belongs to, or None.

    Exactly one placement at the source warehouse covers the day → that placement (the invoice then bills the record to
    its package's customer, also at a site several customers share). Several placements → ambiguous, None. A person whose
    home / secondary warehouse it is (home=True) may be doing the work of another package that runs there that day: then
    None as well (the invoice keeps its site / client rule); with no other package there, the placement."""
    covering = [w for w in (windows or {}).get(employee_id, ()) if len(w) >= 4 and _covers(w, day)]
    if len({w[2] for w in covering}) != 1:
        return None
    assignment_id, package_id = covering[0][2], covering[0][3]
    if home and any(pid != package_id and _covers((start, until), day) for pid, start, until in (site_packages or ())):
        return None
    return assignment_id, package_id


def ingest_records(
    db: Session,
    records: list[dict],
    *,
    source: str,
    system: str = "generic",
    field_mapping: Optional[dict] = None,
    operator_mapping: Optional[dict[str, Any]] = None,
    dedupe_namespace: Optional[str] = None,
    ingest_source_id: Optional[int] = None,
    verification_created_by: Optional[int] = None,
    default_warehouse: Optional[str] = None,
    default_client: Optional[str] = None,
    default_date: Optional[date] = None,
    auto_confirm: bool = False,
    created_by: str = "",
    dry_run: bool = False,
    allowed_employee_ids: Optional[set[int] | list[int]] = None,
    placement_windows: Optional[dict[int, list[tuple]]] = None,
    site_packages: Optional[list[tuple]] = None,
) -> dict:
    """Normalize + match + persist a batch. Caller commits.

    allowed_employee_ids limits whose records are taken (None = anyone). placement_windows ({employee_id: [(from,
    until or None, assignment id, package id)]}) additionally admits a person on the record's work date when one of
    their placements at the source's warehouse covers that date — a WMS source admits the same people its gate admits
    (employee_site_codes: home + secondary warehouses + a placement there that day). Everyone else stays a per-record
    error in the result. A record that exactly one placement covers carries that placement and its work package
    (placement_link; site_packages = the source warehouse's packages (id, from, until)), so the invoice bills it to the
    right customer at a shared site."""
    records = clean_text(records)   # F-26: a pushed batch the request guard did not read (chunked, large): same text the database keeps
    headers: list[str] = []
    for r in records[:50]:
        for k in r.keys():
            if k not in headers:
                headers.append(k)
    header_map = build_header_map(headers, system, field_mapping)
    matcher = Matcher(db, system, operator_mapping=operator_mapping)
    allowed_ids = set(allowed_employee_ids) if allowed_employee_ids is not None else None
    # B2-I2 / F-I3: the stored spellings in the keys of the batch's own work events, read once (duplicate_keys); a work
    # event is an API push only, whose key namespace is dedupe_namespace (else the system)
    batch_events: set[tuple[str, str, str]] = set()
    if source == "api" and header_map.get("work_ref") == "work_ref":
        for raw in records:
            rec = normalize_record(raw, header_map)
            if rec.get("emp_no") and _is_work_ref_event(rec, source, header_map):
                batch_events.add((dedupe_namespace or system, rec["work_ref"], normalize_emp_no(rec["emp_no"])))
    spellings = stored_spellings(db, batch_events, source)

    created, duplicates, unmatched, errors, preview = 0, 0, 0, [], []
    unmatched_records: list[dict] = []
    stock_legs = 0
    created_logs: list[OperationLog] = []
    seen_refs: set = set()
    next_no: Optional[str] = None
    for idx, raw in enumerate(records, start=1):
        rec = normalize_record(raw, header_map)
        leg = (rec["op"] or "").strip().lower()
        if leg in VAS_STOCK_LEGS:  # an older WMS: one value-added service as two stock legs (6.2 #11)
            if VAS_STOCK_LEGS[leg] is None:
                stock_legs += 1
                continue
            rec["op"] = VAS_STOCK_LEGS[leg]
        wd = rec["work_date"] or default_date
        if wd is None:
            errors.append({"row": idx, "error": "缺少日期"})
            continue
        if not (rec["emp_no"] or rec["operator"]):
            errors.append({"row": idx, "error": "缺少操作人/工号"})
            continue
        # 0.12: emp_no / emp_no_raw are 80 characters, operator_ref 100 (an over-long value used to fail the whole insert
        # with a 500 on PostgreSQL, and the WMS outbox retried it for ever)
        if len(rec["emp_no"] or "") > EMP_NO_MAX_LENGTH:
            errors.append({"row": idx, "error": f"工号超过 {EMP_NO_MAX_LENGTH} 个字符"})
            continue
        if len(rec["operator"] or "") > 100:
            errors.append({"row": idx, "error": "操作人超过 100 个字符"})
            continue
        record_warehouse = (rec["warehouse_code"] or default_warehouse or "").strip().upper() or None
        namespace = dedupe_namespace
        if namespace is None and source == "import":
            # File imports from different warehouses often reuse the same WMS line numbers:
            # qualify the key with the row's warehouse so they do not swallow each other.
            namespace = f"{system}:{record_warehouse or '-'}"
        # a shared work reference of an API push is the idempotency key: two events of one person's unit of work count
        # once (work_ref_key); anywhere else the column is only a reference number
        work_key = work_ref_key(rec, source, header_map)
        if rec.get("work_ref") and not work_key and not rec["ref_no"]:
            rec["ref_no"] = rec["work_ref"][:60]
        ext = build_external_reference(namespace or system, work_key or rec["external_ref"])
        legacy_ext = f"{system}:{str(rec['external_ref']).strip()}" if namespace and rec["external_ref"] and not work_key else None
        # 0.12 / B 2.3 rule 3: besides the new key, the key with the string as received (rows booked before 0.12) and the
        # keys of the person's other numbers (6.8 hook) — permanently
        same_event = duplicate_keys(db, rec, source, header_map, namespace or system, spellings) if work_key else []
        # the key of an earlier version (work:<ref>, without the person): still a duplicate, for the same person only —
        # compared with the number as received (emp_no_raw; rows from before 0.12 got their old emp_no copied there
        # before emp_no was normalised), the operator, and the normalised number
        person = rec["emp_no"] or rec["operator"]
        number = normalize_emp_no(rec["emp_no"])
        earlier_work_ext = build_external_reference(namespace or system, f"work:{rec['work_ref']}") if work_key else None
        if ext:
            # Must match the unique constraint uq_oplog_source_ref (source, external_ref) exactly.
            # Legacy (un-namespaced) keys only count as duplicates for the same warehouse.
            legacy_match = and_(OperationLog.external_ref == legacy_ext,
                                OperationLog.warehouse_code == record_warehouse) if legacy_ext else false()
            same_person = [OperationLog.emp_no_raw == person, OperationLog.operator_ref == person]
            if number:
                same_person.append(OperationLog.emp_no == number)
            earlier_work_match = and_(OperationLog.external_ref == earlier_work_ext, or_(*same_person)) \
                if earlier_work_ext else false()
            duplicate_query = select(OperationLog.id).where(
                OperationLog.source == source,
                or_(OperationLog.external_ref.in_([ext, *same_event]), legacy_match, earlier_work_match),
            )
            if ext in seen_refs or (legacy_ext and legacy_ext in seen_refs) or any(k in seen_refs for k in same_event) \
                    or db.scalar(duplicate_query.limit(1)):
                duplicates += 1
                continue
            seen_refs.add(ext)
            seen_refs.update(same_event)

        hours = rec["hours"]
        if not hours and rec["start_time"] and rec["end_time"]:
            hours = compute_hours(rec["start_time"], rec["end_time"])
        log = OperationLog(
            op_no="",
            emp_no=number,                       # only the normalised number (the person's, once matched)
            emp_no_raw=rec["emp_no"],            # as received
            operator_ref=rec["operator"],        # only the operator (0.12: both values are kept)
            op_label=rec["op"],
            op_code=rec["op"][:30] if rec["op"] else None,
            work_date=wd,
            warehouse_code=record_warehouse,
            client=rec["client"] or default_client,
            ref_no=rec["ref_no"],
            qty=rec["qty"],
            error_qty=rec["error_qty"],
            start_time=rec["start_time"],
            end_time=rec["end_time"],
            hours=hours or 0.0,
            source=source,
            source_system=system,
            external_ref=ext,
            source_event_id=str(rec["external_ref"]).strip() if rec["external_ref"] not in (None, "") else None,
            ingest_source_id=ingest_source_id,
            status="pending",
            created_by=created_by,
            notes=rec["notes"],
        )
        apply_match(log, matcher)
        # a WMS source (placement_windows given) also admits the person whose site that day the record's warehouse was
        # by sites.match_sites — before the switch the warehouse of that day's contract too: a late push of a record from
        # before a transfer (B2-P12). A file import keeps the account's scope (B2-I3).
        if allowed_ids is not None and log.employee_id is not None and log.employee_id not in allowed_ids \
                and not _placed_on(placement_windows, log.employee_id, wd) \
                and not (placement_windows is not None and site_of_the_day(db, log.employee_id, wd, record_warehouse)):
            errors.append({"row": idx, "error": "员工不在当前账户的数据范围内"})
            continue
        if placement_windows and log.employee_id is not None:
            link = placement_link(placement_windows, log.employee_id, wd, site_packages=site_packages,
                                  home=allowed_ids is None or log.employee_id in allowed_ids)
            if link is not None:
                log.work_assignment_id, log.work_package_id = link
        if log.status == "unmatched":
            unmatched += 1
            if len(unmatched_records) < 100:
                # what the source needs to know (no person data of other employees: only how many candidates HR has)
                unmatched_records.append({
                    "row": idx, "external_ref": log.source_event_id, "reason": log.match_issue,
                    "candidates": len(matcher.name_candidates(log.operator_ref, wd, record_warehouse))
                    if log.employee_id is None and log.operator_ref else 0,
                })
        elif auto_confirm:
            log.status = "confirmed"
            log.confirmed_by = created_by or "auto"
            log.confirmed_at = datetime.utcnow()
        if dry_run:
            if len(preview) < 20:
                preview.append({
                    "row": idx, "work_date": str(wd), "operator": log.operator_ref or log.emp_no_raw, "emp_name": log.emp_name,
                    "op_label": log.op_label, "op_code": log.op_code, "qty": log.qty, "hours": log.hours,
                    "ref_no": log.ref_no, "status": log.status, "match_issue": log.match_issue,
                })
        else:
            if next_no is None:
                next_no = next_op_no(db)
            log.op_no = next_no
            prefix, seq = next_no.rsplit("-", 1)
            next_no = f"{prefix}-{int(seq) + 1:0{len(seq)}d}"
            db.add(log)
            created_logs.append(log)
        created += 1

    verification_cases_created = 0
    if created_logs:
        db.flush()
        for log in created_logs:
            verification_cases_created += ensure_operation_verification_cases(
                db, log, created_by=verification_created_by
            )

    return {
        "total": len(records),
        "created": 0 if dry_run else created,
        "would_create": created if dry_run else None,
        "duplicates": duplicates,
        "unmatched": unmatched,
        # 0.12 (B 2.8 队列和反馈): which records wait for HR, why, and how many candidate suggestions HR has for them
        "unmatched_records": unmatched_records,
        # stock-flow legs of a value-added service sent by an older WMS: a stock movement, not work (not recorded)
        "stock_legs_ignored": stock_legs,
        "errors": errors[:100],
        "header_map": header_map,
        "preview": preview if dry_run else None,
        "verification_cases_created": verification_cases_created,
    }


def parse_mapping(s: Optional[str]) -> Optional[dict]:
    if not s:
        return None
    try:
        v = json.loads(s)
        return v if isinstance(v, dict) else None
    except json.JSONDecodeError:
        return None
