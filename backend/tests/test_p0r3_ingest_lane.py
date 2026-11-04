"""阶段 0 复查（p0b2f）接入线的修正：一个发现一组测试，每个在 HEAD ebcb54c 上失败、修正后通过。

F-I1  接入源推来的行，「重新匹配」按这个接入源自己的收人规则（主仓 / 副仓是接入源的仓、那天在那里驻场、那天的现场），
      不再套账户的数据范围：W2 账户能把副仓是 W2 的人挂到 W2 WMS 的行上；只在 W1 的人照样被拒，原因写对
F-I3  operation_logs.emp_no 有索引 ix_operation_logs_emp_no（模型 + 已有库的 SQLite / PostgreSQL 迁移）；查旧写法只读
      这次事件自己的防重键（uq_oplog_source_ref 上的 external_ref 前缀），所以上线前只有操作员、至今没挂上人的旧行，
      用规范工号重推也算重复（B2-I2 剩下的那种情况）；员工姓名索引只在操作员真的命中映射或别名时才读，一次请求读一次

PostgreSQL：HR_TEST_PG_URL（默认 postgresql://hr:hr@localhost/hrtest）的临时 schema 里跑，连不上就跳过。"""
import os
import unittest
import uuid
from datetime import date

from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend.database import Base
from backend.models.employee import Employee
from backend.models.operation import IngestSource, OperationLog, OperatorAlias
from backend.models.user import User
from backend.routers import operations as O
from backend.routers.operations import _hash_key
from backend.services import ops_ingest as I
from backend.tests.test_p0_ingest_emp_no import KEY, STEP, Base012

PG_URL = os.environ.get("HR_TEST_PG_URL", "postgresql://hr:hr@localhost/hrtest")
KEY_W2 = "wms-key-w2-p0r3"
DAY = "2026-11-02"


def _pg(url: str) -> str:
    return "postgresql+psycopg2://" + url[len("postgresql://"):] if url.startswith("postgresql://") else url


class _Statements:
    """The SQL statements an engine runs while the block is open."""

    def __init__(self, engine):
        self.engine, self.seen = engine, []

    def _grab(self, conn, cursor, statement, parameters, context, executemany):  # noqa: ARG002
        self.seen.append((statement, parameters))

    def __enter__(self):
        event.listen(self.engine, "before_cursor_execute", self._grab)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, "before_cursor_execute", self._grab)

    def name_reads(self):
        """Statements that read every employee's name (the name index of Matcher, name_aliases)."""
        return [s for s, _p in self.seen if "employees.name" in s and "FROM employees" in s and "WHERE" not in s]


# ── F-I1 ──────────────────────────────────────────────────────────────────────────────────────────────────────────────
class RematchBySourceRuleTests(Base012):
    """W2 (Köln) has its own WMS ingest source. Cleo: home W1, secondary W2. Dan: W1 only."""

    def setUp(self):
        super().setUp()
        self.cleo = Employee(emp_no="YB-2026-060", name="Cleo Neben", status="active", source_type="own",
                             primary_warehouse="W1", secondary_warehouses='["W2"]')
        self.dan = Employee(emp_no="YB-2026-061", name="Dan Eins", status="active", source_type="own", primary_warehouse="W1")
        self.w2 = User(username="w2", password_hash="x", display_name="W2 Lager", role="wh", bound_warehouse="W2")
        self.src2 = IngestSource(name="Köln WMS", system="generic", key_prefix="k2", key_hash=_hash_key(KEY_W2),
                                 default_warehouse="W2", enabled=True, scopes="ops:write")
        self.db.add_all([self.cleo, self.dan, self.w2, self.src2])
        self.db.commit()

    def push_w2(self, record):
        return O.ingest(payload={"records": [{"work_date": DAY, "warehouse_code": "W2", "op": "pick", **record}]},
                        x_api_key=KEY_W2, dry_run=False, db=self.db)

    def unknown_account_row(self, ref, account):
        out = self.push_w2({"external_ref": ref, "operator": account, "qty": 4})
        self.assertEqual((out["created"], out["unmatched"]), (1, 1))
        return self.db.scalar(select(OperationLog).where(OperationLog.source_event_id == ref))

    def test_w2_account_rematch_attaches_the_secondary_w2_worker(self):
        """F-I1（检查员探针 probe_rematch_secondary）：W2 的 WMS 推 Cleo 的号 → 入账（副仓 W2）；第二条只有一个不认识的账号，
        HR 加了别名，W2 账户点「重新匹配」→ 挂上 Cleo（待确认），和接入时一样。HEAD 上 matched 0，原因还写成「不在数据范围内」。"""
        out = self.push_w2({"external_ref": "wms:W2:1", "emp_no": "YB-2026-060", "qty": 3})
        self.assertEqual((out["created"], out["errors"]), (1, []))
        log = self.unknown_account_row("wms:W2:2", "koeln-acc-7")
        self.db.add(OperatorAlias(system="*", alias="koeln-acc-7", employee_id=self.cleo.id))
        self.db.commit()
        res = O.rematch_logs(user=self.w2, db=self.db)
        self.db.refresh(log)
        self.assertEqual((res["checked"], res["matched"]), (1, 1))
        self.assertEqual((log.employee_id, log.status, log.match_issue), (self.cleo.id, "pending", None))

    def test_a_w1_only_worker_is_still_refused_with_the_source_reason(self):
        """Dan works only at W1: the W2 source never takes his records, and its re-match does not either — for the W2
        account and for HR (the source's rule, not the account's scope), with the source's reason."""
        log = self.unknown_account_row("wms:W2:3", "koeln-acc-8")
        self.db.add(OperatorAlias(system="*", alias="koeln-acc-8", employee_id=self.dan.id))
        self.db.commit()
        for who in (self.w2, self.hr):
            res = O.rematch_logs(user=who, db=self.db)
            self.db.refresh(log)
            self.assertEqual(res["matched"], 0, who.username)
            self.assertEqual((log.employee_id, log.status, log.match_issue), (None, "unmatched", "员工映射不属于接入源绑定仓库"))
        out = self.push_w2({"external_ref": "wms:W2:4", "emp_no": "YB-2026-061", "qty": 1})
        self.assertEqual((out["created"], [e["error"] for e in out["errors"]]), (0, ["员工不在当前账户的数据范围内"]))

    def test_a_row_without_a_source_keeps_the_account_scope(self):
        """A file-import row (no ingest source) of W2: the W2 account still cannot attach Cleo (home W1, not in its scope —
        the import refuses her the same way, B2-I3); HR can."""
        log = OperationLog(op_no="OP-IMP-1", operator_ref="koeln-acc-9", op_label="pick", work_date=date(2026, 11, 2),
                           warehouse_code="W2", qty=5, source="import", status="unmatched", match_issue="员工未识别: koeln-acc-9")
        self.db.add_all([log, OperatorAlias(system="*", alias="koeln-acc-9", employee_id=self.cleo.id)])
        self.db.commit()
        O.rematch_logs(user=self.w2, db=self.db)
        self.db.refresh(log)
        self.assertEqual((log.employee_id, log.match_issue), (None, "员工不在当前账户的数据范围内"))
        O.rematch_logs(user=self.hr, db=self.db)
        self.db.refresh(log)
        self.assertEqual((log.employee_id, log.status), (self.cleo.id, "pending"))


# ── F-I3: the index ───────────────────────────────────────────────────────────────────────────────────────────────────
class EmpNoIndexTests(unittest.TestCase):
    def run_case(self, engine):
        from backend.database import _index_operation_logs_emp_no
        Base.metadata.create_all(engine)
        indexes = lambda: {ix["name"]: ix["column_names"] for ix in inspect(engine).get_indexes("operation_logs")}  # noqa: E731
        self.assertEqual(indexes().get("ix_operation_logs_emp_no"), ["emp_no"], "a new database: from the model")
        with engine.begin() as conn:   # a database from before F-I3
            conn.execute(text("DROP INDEX ix_operation_logs_emp_no"))
        self.assertNotIn("ix_operation_logs_emp_no", indexes())
        with engine.begin() as conn:
            self.assertTrue(_index_operation_logs_emp_no(conn))
        self.assertEqual(indexes().get("ix_operation_logs_emp_no"), ["emp_no"])
        with engine.begin() as conn:
            self.assertFalse(_index_operation_logs_emp_no(conn), "every later start does nothing")

    def test_sqlite(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        try:
            self.run_case(engine)
        finally:
            engine.dispose()

    def test_postgresql(self):
        schema = f"t_fi3_{uuid.uuid4().hex[:10]}"
        try:
            admin = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3})
            with admin.begin() as c:
                c.execute(text(f'CREATE SCHEMA "{schema}"'))
        except Exception as exc:  # noqa: BLE001 — no PostgreSQL here; the SQLite case remains
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        engine = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3, "options": f"-csearch_path={schema}"})
        try:
            self.run_case(engine)
        finally:
            engine.dispose()
            with admin.begin() as c:
                c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


# ── F-I3: the spelling lookup reads the event's own keys ──────────────────────────────────────────────────────────────
class _SpellingCases:
    """Rows exactly as the code before 0.12 stored them (the key built with the person as sent then)."""

    def old_row(self, n, ref, person, *, emp_no=None, raw=None, operator=None, employee_id=None, qty=2):
        self.db.add(OperationLog(op_no=f"OP-OLD-{n}", emp_no=emp_no, emp_no_raw=raw, operator_ref=operator,
                                 employee_id=employee_id, op_label="vas_relabel", op_code="vas_relabel",
                                 work_date=date(2026, 11, 2), warehouse_code="W1", qty=qty, source="api",
                                 source_system="generic", ingest_source_id=self.src.id,
                                 status="pending" if employee_id else "unmatched",
                                 external_ref=I.build_external_reference(self.ns, f"work:{ref}:{person}")))
        self.db.commit()

    def check_operator_only_residual(self):
        """B2-I2 residual: an old operator-only row nobody has matched (emp_no NULL), its key work:{ref}:yb-2026-012. The
        WMS re-pushes the event with the normalised number and no operator → a duplicate, nothing booked twice."""
        self.old_row(1, "vas:o-6:1", "yb-2026-012", operator="yb-2026-012")
        pieces = self.db.scalar(select(func.sum(OperationLog.qty)))
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-6:1", "emp_no": "YB-2026-012", "external_ref": "n1"}]), (0, 1))
        # with an operator account that is not a spelling of the number: still the same event
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-6:1", "emp_no": "YB-2026-012", "operator": "wms-acc-1",
                                       "external_ref": "n2"}]), (0, 1))
        self.assertEqual(self.db.scalar(select(func.sum(OperationLog.qty))), pieces)
        # another person's step on the same reference is booked
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-6:1", "emp_no": "YB-2026-030", "external_ref": "n3"}]), (1, 0))


class SpellingLookupTests(_SpellingCases, Base012):
    def test_old_operator_only_row_without_a_person_is_a_duplicate(self):
        """F-I3 / B2-I2 剩下的情况（HEAD 上会再记一次）。"""
        self.check_operator_only_residual()

    def test_old_row_re_assigned_by_hr_is_still_the_same_event(self):
        """The old row of yb-2026-012 that HR later moved to Ben (emp_no YB-2026-030 now): its key still says it is Ann's
        event — the re-push with YB-2026-012 is a duplicate (the key is read, not the row's current number)."""
        self.old_row(2, "vas:o-7:2", "yb-2026-012", emp_no="YB-2026-030", raw="yb-2026-012", operator="yb-2026-012",
                     employee_id=self.ben.id)
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-7:2", "emp_no": "YB-2026-012", "external_ref": "n4"}]), (0, 1))

    def test_lookup_is_a_range_on_the_events_own_keys(self):
        """The spelling statement of a push is a range on uq_oplog_source_ref (source, external_ref) — not a read of every
        row of the number or of the source (HEAD: emp_no IN (…) AND source = 'api', no index on emp_no)."""
        for n in range(30):   # Ann's other events: not read
            self.old_row(100 + n, f"vas:o-{n}:9", "YB-2026-012", emp_no="YB-2026-012", raw="YB-2026-012",
                         operator="YB-2026-012", employee_id=self.ann.id)
        with _Statements(self.engine) as st:
            self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-99:1", "emp_no": "YB-2026-012",
                                           "operator": "wms-acc-1", "external_ref": "n9"}]), (1, 0))
        # the statements that read stored spellings: emp_no_raw / operator_ref in what they select from operation_logs
        lookups = [(s, p) for s, p in st.seen if "FROM operation_logs" in s and s.lstrip().upper().startswith("SELECT")
                   and "emp_no_raw" in s.split("FROM")[0] and "operator_ref" in s.split("FROM")[0]]
        self.assertTrue(lookups, "the push read no stored spellings")
        conn = self.db.connection()
        for statement, parameters in lookups:
            plan = " | ".join(str(r[-1]) for r in conn.exec_driver_sql("EXPLAIN QUERY PLAN " + statement, parameters).all())
            self.assertIn("sqlite_autoindex_operation_logs_1 (source=? AND external_ref>? AND external_ref<?)", plan, plan)
        out = I.stored_spellings(self.db, [(self.ns, "vas:o-3:9", "YB-2026-012"), (self.ns, "vas:o-99:1", "YB-2026-012")], "api")
        self.assertEqual(out, {(I.work_key_prefix(self.ns, "vas:o-3:9"), "YB-2026-012"): set(),
                               (I.work_key_prefix(self.ns, "vas:o-99:1"), "YB-2026-012"): set()})

    def test_hashed_keys_are_still_found(self):
        """A key longer than 120 characters was stored hashed: its spellings come from the person's rows (emp_no_raw)."""
        long_ref = "vas:" + "x" * 64 + ":123456789"
        # as received then (trimmed only at the ends): the inner spaces normalise away, the key is over 120 characters
        spelling = "yb    -    2026    -    012"
        self.assertEqual(I.normalize_emp_no(spelling), "YB-2026-012")
        self.old_row(3, long_ref, spelling, emp_no="YB-2026-012", raw=spelling, operator=spelling, employee_id=self.ann.id)
        stored = self.db.scalar(select(OperationLog.external_ref).where(OperationLog.op_no == "OP-OLD-3"))
        self.assertIn(":sha256:", stored)
        self.assertEqual(self.counts([{**STEP, "work_ref": long_ref, "emp_no": "YB-2026-012", "external_ref": "n5"}]), (0, 1))


class SpellingLookupLinguisticTests(_SpellingCases, Base012):
    """The access path of a PostgreSQL database with a linguistic collation (en_US / de_DE: a range on external_ref is no
    prefix search there): ix_operation_logs_emp_no with the prefixes as a filter — same answers, run on SQLite here."""

    def setUp(self):
        super().setUp()
        key = self.engine.url.render_as_string(hide_password=True)
        self._saved = I._CODEPOINT_ORDER.get(key)
        I._CODEPOINT_ORDER[key] = False
        self.addCleanup(self._restore, key)

    def _restore(self, key):
        if self._saved is None:
            I._CODEPOINT_ORDER.pop(key, None)
        else:
            I._CODEPOINT_ORDER[key] = self._saved

    def test_old_operator_only_row_without_a_person_is_a_duplicate(self):
        self.check_operator_only_residual()

    def test_hashed_keys_are_still_found(self):
        long_ref = "vas:" + "y" * 64 + ":987654321"
        spelling = "ｙｂ    －    ２０２６    －    ０１２"
        self.assertEqual(I.normalize_emp_no(spelling), "YB-2026-012")
        self.old_row(4, long_ref, spelling, emp_no="YB-2026-012", raw=spelling, operator=spelling, employee_id=self.ann.id)
        self.assertIn(":sha256:", self.db.scalar(select(OperationLog.external_ref).where(OperationLog.op_no == "OP-OLD-4")))
        self.assertEqual(self.counts([{**STEP, "work_ref": long_ref, "emp_no": "YB-2026-012", "external_ref": "n6"}]), (0, 1))
        # the short key of an operator-only row on the same long reference: by its prefix, not by a number
        self.old_row(5, long_ref, "yb-2026-030", operator="yb-2026-030")
        self.assertEqual(self.counts([{**STEP, "work_ref": long_ref, "emp_no": "YB-2026-030", "external_ref": "n7"}]), (0, 1))


class CodepointOrderTests(unittest.TestCase):
    def test_sqlite_is_ranged(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            self.assertTrue(I.external_ref_codepoint_order(db))
        finally:
            db.close()
            engine.dispose()

    def test_postgresql_answer_matches_its_collation(self):
        """On the PostgreSQL of HR_TEST_PG_URL: ranged exactly when a range on external_ref is a prefix search there, and
        the residual of B2-I2 is caught either way."""
        schema = f"t_fi3c_{uuid.uuid4().hex[:10]}"
        try:
            admin = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3})
            with admin.begin() as c:
                c.execute(text(f'CREATE SCHEMA "{schema}"'))
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        engine = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3, "options": f"-csearch_path={schema}"})
        try:
            Base.metadata.create_all(engine)
            db = sessionmaker(bind=engine)()
            prefix = "3:wms:W1:work:vas:o-1:7:"
            keys = [prefix + s for s in ("YB-2026-012", "yb-2026-012", "ｙｂ－２０２６－０１２", "op:wms-acc", "–y")]
            others = ["3:wms:W1:work:vas:o-1:70:YB-2026-012", "3:wms:W1:work:vas:o-1:7", "3:WMS:W1:work:vas:o-1:7:z"]
            for n, ref in enumerate(keys + others):
                db.add(OperationLog(op_no=f"OP-C-{n}", work_date=date(2026, 11, 2), qty=1, source="api", external_ref=ref,
                                    status="unmatched", operator_ref="x"))
            db.commit()
            in_range = set(db.scalars(select(OperationLog.external_ref).where(
                OperationLog.source == "api", OperationLog.external_ref >= prefix,
                OperationLog.external_ref < prefix[:-1] + ";")).all())
            self.assertEqual(I.external_ref_codepoint_order(db), in_range == set(keys))
            out = I.stored_spellings(db, [("3:wms:W1", "vas:o-1:7", "YB-2026-012")], "api")
            self.assertEqual(out[(prefix, "YB-2026-012")], {"yb-2026-012", "ｙｂ－２０２６－０１２"})
            db.close()
        finally:
            engine.dispose()
            with admin.begin() as c:
                c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


# ── F-I3: the employee name index ─────────────────────────────────────────────────────────────────────────────────────
class NameIndexTests(Base012):
    def test_a_push_matched_by_number_does_not_read_every_name(self):
        """Our WMS sends its account id as operator with every record: a record matched by its number reads no names
        (HEAD: every employee's name on every such push)."""
        with _Statements(self.engine) as st:
            out = self.push([{**STEP, "emp_no": "YB-2026-012", "operator": "wms-acc-1", "external_ref": "wms:W1:n1"}])
        self.assertEqual((out["created"], out["unmatched"]), (1, 0))
        self.assertEqual(st.name_reads(), [])

    def test_an_alias_that_is_a_name_is_still_not_used(self):
        """B2-I4 unchanged: once an alias matches the operator, the names are read and a name alias is not used."""
        self.db.add(OperatorAlias(system="*", alias="Anna Schmidt", employee_id=self.anna1.id))
        self.db.commit()
        with _Statements(self.engine) as st:
            out = self.push([{**STEP, "operator": "Anna Schmidt", "external_ref": "wms:W1:n2", "work_ref": "vas:o-2:1"}])
        self.assertEqual((out["created"], out["unmatched"]), (1, 1))
        self.assertEqual(len(st.name_reads()), 1)

    def test_rematch_reads_the_names_once_per_request(self):
        """Rows of two ingest sources (two matchers) whose operators are aliases, re-matched by HR: the names are read once
        for the whole request (HEAD: once per matcher, and again for the name-alias list)."""
        src2 = IngestSource(name="Köln WMS", system="generic", key_prefix="k2", key_hash=_hash_key(KEY_W2),
                            default_warehouse="W2", enabled=True, scopes="ops:write")
        self.db.add(src2)
        self.db.commit()
        for n, (src, wh, account) in enumerate(((self.src, "W1", "acc-w1"), (src2, "W2", "acc-w2"))):
            self.db.add(OperationLog(op_no=f"OP-R-{n}", operator_ref=account, op_label="pick", work_date=date(2026, 11, 2),
                                     warehouse_code=wh, qty=1, source="api", source_system="generic", ingest_source_id=src.id,
                                     external_ref=f"{src.id}:generic:{wh}:wms:{wh}:{n}", status="unmatched",
                                     match_issue=f"员工未识别: {account}"))
        self.db.add_all([OperatorAlias(system="*", alias="acc-w1", employee_id=self.ann.id),
                         OperatorAlias(system="*", alias="acc-w2", employee_id=self.anna_w2.id)])
        self.db.commit()
        with _Statements(self.engine) as st:
            res = O.rematch_logs(user=self.hr, db=self.db)
        self.assertEqual((res["checked"], res["matched"]), (2, 2))
        self.assertEqual(len(st.name_reads()), 1, st.name_reads())


if __name__ == "__main__":
    unittest.main()
