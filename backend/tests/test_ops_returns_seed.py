"""Which operation types are 'new' to customer files (docs/逆向处理与售后维修专项方案.md 4.0; money rule: an existing
customer's file maps exactly as before the returns codes): only the rows the returns seed itself inserted — never a type HR
had created with one of the 21 codes before the round (the P0 round's fixtures: RET_INSPECT 9,99 'Retourenprüfung',
RELABEL 5,00 'Umetikettierung', RET_GRADE 退货分级). The seed records the ids it inserts (system setting, JSON list) and
keeps that record over restarts and HR edits; a database the returns seed ran on before the record existed gets it
derived once: still exactly as seeded (code, names, category, unit, no client), prices 0, and not used by an operation
record older than the seed. Our WMS's ret_* / vas_* events keep using the action map. A customer file's 'destroy' keeps a
type HR had created before the round (only our WMS's stock write-off is never work)."""
import json
import unittest
from datetime import date, datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.operation import IngestSource, OperationLog, OperationType
from backend.models.system_setting import SystemSetting
from backend.models.wms_link import WmsInstance
from backend.seed.init_data import OPERATION_TYPES, seed_operation_types
from backend.services import ops_ingest
from backend.services.ops_ingest import RETURNS_CODES, Matcher, ingest_records
from backend.tests.test_ops_codes import CLIENTS, CORPUS, CUSTOM, H3, PRE_ROUND_TYPES, old_op_type

SYSTEMS = ("generic", "mabang", "lingxing", "eccang", "ybkpi", "container_app")
SEED_DEFS = {d["code"]: d for d in OPERATION_TYPES if d["code"] in H3}
# types HR created with returns codes in the P0 round (backend/tests/test_invoice_package_prices.py and
# test_ingest_package_sop.py at b442e4d): priced, with their own names; the returns seed then skips these codes
P0 = [{"code": "RET_INSPECT", "name": "RET_INSPECT", "name_de": "Retourenprüfung", "unit": "件", "client_rate": 9.99},
      {"code": "RELABEL", "name": "RELABEL", "name_de": "Umetikettierung", "unit": "件", "client_rate": 5.0},
      {"code": "RET_GRADE", "name": "退货分级", "unit": "件", "is_active": True},
      {"code": "REP_LABOR", "name": "REP_LABOR", "name_de": "Reparaturarbeitszeit", "unit": "小时", "client_rate": 38.0}]
# the texts of those types, and the seed's names of the codes it skipped
P0_TEXTS = ["Retourenprüfung", "retourenprüfung", "RET_INSPECT", "ret_inspect ", "Umetikettierung", "umetikettierung",
            "RELABEL", "relabel", "Relabel", "relabeling", "Relabel 10 Stück", "退货分级", "RET_GRADE", "Reparaturarbeitszeit",
            "REP_LABOR", "退货初检", "Retouren-Erstprüfung", "退货换标", "Umetikettierung (Retoure)",
            "Retouren-Klassifizierung (Grading)", "维修工时（换模块，15 分钟计）"]
TEXTS = CORPUS + P0_TEXTS
T0 = datetime(2026, 1, 5, 8, 0)               # the earlier seed
P0_AT = datetime(2026, 9, 1, 9, 0)             # HR creates the P0 types, one at a time
WIP_SEED_AT = datetime(2026, 10, 20, 6, 0)     # the returns seed of an earlier R1 build (no record kept)


def make_db(types=()):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    for t in types:
        db.add(OperationType(**t))
        db.flush()
    db.commit()
    return engine, db


def at(types, start, step=timedelta(0)):
    return [{**t, "created_at": start + i * step} for i, t in enumerate(types)]


def code(matcher, op, client=None, source_id=None):
    t = matcher.op_type(op, client, source_id)
    return t.code if t else None


def record(db):
    row = db.get(SystemSetting, ops_ingest.RETURNS_SEED_KEY)
    return None if row is None else json.loads(row.value)


def wip_seed(db, at_time=WIP_SEED_AT):
    """The returns seed of an earlier R1 build: inserts the missing codes in one flush and keeps no record."""
    for i, d in enumerate(d for d in OPERATION_TYPES if d["code"] in H3):
        if db.scalar(select(OperationType.id).where(OperationType.code == d["code"])) is None:
            db.add(OperationType(**d, created_at=at_time + timedelta(milliseconds=i)))
    db.commit()


class Fixture(unittest.TestCase):
    def db(self, types=()):
        engine, db = make_db(types)
        self.addCleanup(engine.dispose)
        self.addCleanup(db.close)
        return db

    def ids(self, db, *codes):
        return {db.scalar(select(OperationType.id).where(OperationType.code == c)) for c in codes}

    def assert_files_map_as_before(self, before, after, texts=TEXTS):
        """Every text of a customer file / another system: the type of that time wherever one took it (the same row: the
        codes are unique); only a text nothing took may reach a row the returns seed inserted."""
        old_types = before.scalars(select(OperationType).order_by(OperationType.id)).all()
        seeded = ops_ingest.returns_seed_ids(after)
        for system in SYSTEMS:
            m = Matcher(after, system)
            for client in CLIENTS:
                for op in texts:
                    old = old_op_type(old_types, op, client)
                    new = m.op_type(op, client)
                    if old is not None:
                        self.assertEqual(new.code if new else None, old.code, (system, client, op))
                        self.assertEqual((new.client_rate, new.name_de), (old.client_rate, old.name_de), (system, client, op))
                    elif new is not None:
                        self.assertIn(new.id, seeded, (system, client, op))


class PreRoundTypesTests(Fixture):
    """The P0 round's types with returns codes stay in the earlier matching."""

    def test_p0_types_keep_mapping_customer_file_texts_as_at_b442e4d(self):
        before = self.db(at(PRE_ROUND_TYPES + CUSTOM, T0) + at(P0, P0_AT, timedelta(minutes=7)))
        after = self.db(at(PRE_ROUND_TYPES + CUSTOM, T0) + at(P0, P0_AT, timedelta(minutes=7)))
        self.assertEqual(seed_operation_types(after), len(H3) - len(P0))
        after.commit()
        self.assert_files_map_as_before(before, after)
        # the priced types keep their texts and prices
        m = Matcher(after)
        for op, (want, rate) in {"Retourenprüfung": ("RET_INSPECT", 9.99), "RET_INSPECT": ("RET_INSPECT", 9.99),
                                 "Umetikettierung": ("RELABEL", 5.0), "RELABEL": ("RELABEL", 5.0), "relabel": ("RELABEL", 5.0),
                                 "退货分级": ("RET_GRADE", 0.0), "RET_GRADE": ("RET_GRADE", 0.0),
                                 "Reparaturarbeitszeit": ("REP_LABOR", 38.0)}.items():
            t = m.op_type(op)
            self.assertEqual((t.code, t.client_rate), (want, rate), op)
        self.assertFalse(self.ids(after, *[t["code"] for t in P0]) & ops_ingest.returns_seed_ids(after))
        self.assertEqual(set(record(after)), self.ids(after, *(set(H3) - {t["code"] for t in P0})))

    def test_after_an_earlier_returns_seed_without_the_record(self):
        # the P0 types, an earlier R1 build's seed (no record), then this build's seed derives the record once
        before = self.db(at(PRE_ROUND_TYPES + CUSTOM, T0) + at(P0, P0_AT, timedelta(minutes=7)))
        after = self.db(at(PRE_ROUND_TYPES + CUSTOM, T0) + at(P0, P0_AT, timedelta(minutes=7)))
        p0_type = after.scalar(select(OperationType).where(OperationType.code == "RET_INSPECT"))
        after.add(OperationLog(op_no="OP-1", op_type_id=p0_type.id, op_code="RET_INSPECT", work_date=date(2026, 9, 2), qty=3,
                               source="import", status="pending", created_at=datetime(2026, 9, 2, 10, 0)))
        after.commit()
        wip_seed(after)
        new_rows = self.ids(after, *(set(H3) - {t["code"] for t in P0}))
        # before this build's seed has run: the matcher derives the same
        self.assertEqual(ops_ingest.returns_seed_ids(after), new_rows)
        self.assert_files_map_as_before(before, after)
        self.assertEqual(seed_operation_types(after), 0)
        after.commit()
        self.assertEqual(set(record(after)), new_rows)
        self.assert_files_map_as_before(before, after)

    def test_a_customer_file_stores_the_p0_types(self):
        db = self.db(at(PRE_ROUND_TYPES, T0) + at(P0, P0_AT, timedelta(minutes=7)))
        seed_operation_types(db)
        db.add(Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1"))
        db.commit()
        texts = ["Retourenprüfung", "Umetikettierung", "relabel", "退货分级", "RET_GRADE", "Reparaturarbeitszeit", "退货初检"]
        rows = [{"工号": "E1", "日期": "2026-11-05", "作业类型": op, "数量": 1, "作业单号": f"f-{i}"} for i, op in enumerate(texts)]
        out = ingest_records(db, rows, source="import", system="generic", default_warehouse="W1")
        db.commit()
        self.assertEqual((out["created"], out["unmatched"]), (len(texts), 0))
        got = db.execute(select(OperationLog.op_label, OperationLog.op_code, OperationType.client_rate)
                         .join(OperationType, OperationType.id == OperationLog.op_type_id).order_by(OperationLog.id)).all()
        self.assertEqual([tuple(r) for r in got], [
            ("Retourenprüfung", "RET_INSPECT", 9.99), ("Umetikettierung", "RELABEL", 5.0), ("relabel", "RELABEL", 5.0),
            ("退货分级", "RET_GRADE", 0.0), ("RET_GRADE", "RET_GRADE", 0.0), ("Reparaturarbeitszeit", "REP_LABOR", 38.0),
            ("退货初检", "RET", 0.0)])

    def test_our_wms_events_still_use_the_action_map(self):
        db = self.db(at(PRE_ROUND_TYPES + CUSTOM, T0) + at(P0, P0_AT, timedelta(minutes=7)))
        seed_operation_types(db)
        paired = IngestSource(name="WMS · Kunde A", system="generic", key_prefix="p", key_hash="h-p", default_warehouse="W1",
                              enabled=True, scopes="ops:write")
        db.add(paired)
        db.flush()
        db.add(WmsInstance(name="Kunde A", warehouse_code="W1", base_url="https://wms-a.example.com", tenant_slug="kunde-a",
                           secret_cipher="x", ingest_source_id=paired.id))
        db.commit()
        p0 = {c: db.scalar(select(OperationType).where(OperationType.code == c)) for c in ("RET_INSPECT", "RELABEL", "RET_GRADE")}
        seeded_photo = db.scalar(select(OperationType).where(OperationType.code == "RET_PHOTO"))
        events = {"ret_inspect": p0["RET_INSPECT"], "ret_relabel": p0["RELABEL"], "ret_grade": p0["RET_GRADE"],
                  "ret_photo": seeded_photo, "return_inspect": p0["RET_INSPECT"], "return_relabel": p0["RELABEL"],
                  "relabel": p0["RELABEL"], "Umetikettierung": p0["RELABEL"], "Retourenprüfung": p0["RET_INSPECT"]}
        for m, source in ((Matcher(db, "wms"), None), (Matcher(db, "generic"), paired.id)):
            for op, want in events.items():
                self.assertEqual(m.op_type(op, None, source).id, want.id, op)
            for op in ("vas_relabel", "vas_relabel_in", "贴标"):
                self.assertEqual(code(m, op, None, source), "LABEL", op)
            self.assertEqual(code(m, "vas_repack", None, source), "VAS_REPACK")
            self.assertEqual(code(m, "退货初检", None, source), "RET")            # the seed's name of a code it skipped
            self.assertIsNone(m.op_type("destroy", None, source))                # the WMS stock write-off is no work
            self.assertIsNone(m.op_type("ret_wrap_label", None, source))         # an unmapped event is never guessed
        # the ret_* namespace is our WMS's from any source; a customer file's own texts keep the earlier matching
        m = Matcher(db, "generic")
        self.assertEqual(m.op_type("ret_inspect").id, p0["RET_INSPECT"].id)
        self.assertEqual(code(m, "退货初检"), "RET")
        self.assertEqual(code(m, "return_inspect"), "RET")


class SeedRecordTests(Fixture):
    def test_fresh_install_records_every_returns_row_it_inserts(self):
        from backend.seed.init_data import run_seed
        db = self.db()
        run_seed(db)
        db.commit()
        seeded = self.ids(db, *H3)
        self.assertEqual(set(record(db)), seeded)
        self.assertEqual(len(record(db)), len(H3))
        m = Matcher(db)
        self.assertEqual({t.code for t in m._returns_types}, set(H3))
        self.assertFalse({t.code for t in m._earlier_types} & RETURNS_CODES)
        # unchanged: a customer file's texts as before, the returns names only where nothing took them
        for op, want in {"repack": "PACK", "退货初检": "RET", "退货换标": "LABEL", "relabeling": "LABEL", "Retoure": "RET",
                         "STORE_RET": "STORE_RET", "开箱视频": "RET_VIDEO", "destroy": None, "DESTROY": "DESTROY"}.items():
            self.assertEqual(code(m, op), want, op)

    def test_the_record_survives_restarts_and_hr_edits(self):
        engine, db = make_db()
        self.addCleanup(engine.dispose)
        seed_operation_types(db)
        db.commit()
        first = record(db)
        inspect = db.scalar(select(OperationType).where(OperationType.code == "RET_INSPECT"))
        inspect.client_rate, inspect.name_de = 1.8, "Retourenprüfung Kunde A"     # HR prices and renames a seeded row
        inspect_id = inspect.id
        photo = db.scalar(select(OperationType).where(OperationType.code == "RET_PHOTO"))
        photo_id = photo.id
        db.delete(photo)                                                        # and replaces another with its own
        db.commit()
        db.add(OperationType(code="RET_PHOTO", name="拍照（客户标准）", unit="件", client_rate=0.9, keywords="foto"))
        db.commit()
        hr_photo = db.scalar(select(OperationType.id).where(OperationType.code == "RET_PHOTO"))
        db.close()
        for _ in range(2):                                                      # two restarts
            db = sessionmaker(bind=engine)()
            self.assertEqual(seed_operation_types(db), 0)
            db.commit()
            db.close()
        db = sessionmaker(bind=engine)()
        self.addCleanup(db.close)
        now = set(record(db))
        self.assertEqual(now, set(first) - {photo_id})
        self.assertIn(inspect_id, now)                                          # an edit does not make it an earlier type
        self.assertNotIn(hr_photo, now)
        m = Matcher(db)
        self.assertEqual(code(m, "退货初检"), "RET")
        self.assertEqual(code(m, "Retourenprüfung Kunde A"), "RET")             # 'retoure' of RET, as before the round
        self.assertEqual(m.op_type("Foto 3").id, hr_photo)                      # HR's own type is an earlier one
        self.assertEqual(len(db.scalars(select(SystemSetting).where(SystemSetting.key == ops_ingest.RETURNS_SEED_KEY)).all()), 1)

    def test_derivation_counts_only_rows_still_as_seeded_and_not_used_before_the_seed(self):
        d = SEED_DEFS
        hr_before = [
            {**d["RET_PHOTO"], "created_at": datetime(2026, 8, 1, 9, 0)},    # exactly the seed's row, used before: HR's
            {**d["RET_VIDEO"], "created_at": datetime(2026, 8, 5, 9, 0)},    # exactly the seed's row, never used
            {**d["RTV"], "client_rate": 6.5, "created_at": datetime(2026, 8, 7, 9, 0)},          # priced
            {**d["CLEAN"], "client": "ACME", "created_at": datetime(2026, 8, 8, 9, 0)},          # a client's
            {**d["BATT"], "name_de": "Akku-Handling", "created_at": datetime(2026, 8, 9, 9, 0)},  # its own name
        ]
        db = self.db(at(PRE_ROUND_TYPES, T0) + hr_before)
        photo = db.scalar(select(OperationType.id).where(OperationType.code == "RET_PHOTO"))
        db.add(OperationLog(op_no="OP-1", op_type_id=photo, op_code="RET_PHOTO", work_date=date(2026, 9, 1), qty=1,
                            source="import", status="pending", created_at=datetime(2026, 9, 1, 12, 0)))
        db.commit()
        wip_seed(db)
        # after the earlier seed: HR priced one seeded row, renamed another, re-matched an older record onto a third
        db.scalar(select(OperationType).where(OperationType.code == "REPACK")).client_rate = 2.5
        db.scalar(select(OperationType).where(OperationType.code == "LIQ_PREP")).name = "清货（客户 A）"
        grade = db.scalar(select(OperationType.id).where(OperationType.code == "RET_GRADE"))
        db.add(OperationLog(op_no="OP-2", op_type_id=grade, op_code="RET_GRADE", work_date=date(2026, 9, 3), qty=1,
                            source="import", status="pending", created_at=datetime(2026, 9, 3, 12, 0)))
        db.commit()
        not_seeded = {"RET_PHOTO", "RTV", "CLEAN", "BATT", "REPACK", "LIQ_PREP"}
        want = self.ids(db, *(set(H3) - not_seeded))
        self.assertIn(grade, want)
        self.assertEqual(ops_ingest.derive_returns_seed_ids(db), want)
        self.assertIsNone(record(db))                                          # read-only
        seed_operation_types(db)
        db.commit()
        self.assertEqual(set(record(db)), want)
        # the earlier types among them keep their texts; the seed's rows only take what nothing else takes
        m = Matcher(db)
        self.assertEqual(code(m, "退货标准照片组"), "RET_PHOTO")                 # HR's RET_PHOTO, as before
        self.assertEqual(code(m, "Akku-Handling"), "BATT")
        # a seeded row HR priced or renamed before the record existed cannot be told apart from one HR created: it is
        # an earlier type (with HR's price); a recorded row stays recorded however HR edits it later
        self.assertTrue({"REPACK", "LIQ_PREP"} <= {t.code for t in m._earlier_types})
        db.scalar(select(OperationType).where(OperationType.code == "RET_GRADE")).client_rate = 1.5
        db.commit()
        seed_operation_types(db)
        db.commit()
        self.assertEqual(set(record(db)), want)

    def test_seed_date_is_the_start_of_the_largest_batch(self):
        t = datetime(2026, 10, 20, 6, 0)
        self.assertIsNone(ops_ingest._seed_date([None, None]))
        self.assertEqual(ops_ingest._seed_date([datetime(2026, 8, 1), None, t, t + timedelta(seconds=1),
                                                t + timedelta(seconds=2), datetime(2026, 11, 1)]), t)
        self.assertEqual(ops_ingest._seed_date([datetime(2026, 8, 1), datetime(2026, 9, 1)]), datetime(2026, 9, 1))


class StockActionTests(Fixture):
    def test_a_customer_files_destroy_keeps_a_type_hr_created_before_the_round(self):
        hr = [{"code": "DESTROY", "name": "报废销毁", "name_de": "Verschrottung", "unit": "件", "client_rate": 3.0},
              {"code": "SCRAP", "name": "报废", "unit": "件", "client_rate": 1.0, "keywords": "destroy,scrap"}]
        for types in (hr, hr[1:]):
            before = self.db(at(PRE_ROUND_TYPES + CUSTOM, T0) + at(types, P0_AT, timedelta(minutes=5)))
            after = self.db(at(PRE_ROUND_TYPES + CUSTOM, T0) + at(types, P0_AT, timedelta(minutes=5)))
            seed_operation_types(after)
            after.commit()
            self.assert_files_map_as_before(before, after, TEXTS + ["destroy", "destroy 3 Stück"])
            want = types[0]["code"]
            for system in SYSTEMS:
                self.assertEqual(code(Matcher(after, system), "destroy"), want, (system, types[0]["code"]))
            # our WMS's stock write-off is never work, whatever HR had created
            wms = Matcher(after, "wms")
            self.assertIsNone(wms.op_type("destroy"))
            self.assertIn("ret_destroy", wms.unmatched_reason("destroy"))
            self.assertEqual(code(wms, "ret_destroy"), "DESTROY")
        # nothing from before takes it: unmatched, as before (never the seeded DESTROY)
        fresh = self.db(at(PRE_ROUND_TYPES, T0))
        seed_operation_types(fresh)
        fresh.commit()
        for system in SYSTEMS + ("*",):
            self.assertIsNone(Matcher(fresh, system).op_type("destroy"), system)
        self.assertEqual(code(Matcher(fresh), "DESTROY"), "DESTROY")


if __name__ == "__main__":
    unittest.main()
