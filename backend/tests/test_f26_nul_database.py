"""F-26, the database layer: every string bound to a statement loses its NUL before the driver sees it (PostgreSQL refuses it with
an error, the caller gets a 500) — whatever way the text came in: JSON, a form, an uploaded file's name, an imported cell."""
import asyncio
import os
import unittest
import uuid
from datetime import date
from unittest import mock

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend import database
from backend.database import Base, get_db, install_nul_filter
from backend.models.clock import ClockEvent
from backend.models.dispatch import TalentPool
from backend.models.employee import Employee
from backend.models.operation import OperationLog
from backend.models.personnel import FileBlob
from backend.models.timesheet import Timesheet
from backend.models.warehouse import Warehouse
from backend.nul import strip_nul
from backend.routers import website
from backend.seed.init_data import seed_operation_types
from backend.services import time_audit
from backend.services.file_store import store_bytes
from backend.services.ops_ingest import ingest_records, read_tabular_file

PG_URL = os.environ.get("HR_TEST_PG_URL", "postgresql://hr:hr@localhost/hrtest")


class StripNulTests(unittest.TestCase):
    def test_strings_lists_tuples_and_dicts_are_cleaned_to_any_depth(self):
        self.assertEqual(strip_nul("a\x00b\x00"), "ab")
        self.assertEqual(strip_nul(["a\x00", ("b\x00", 1), {"k\x00": ["v\x00"]}]), ["a", ("b", 1), {"k": ["v"]}])
        self.assertEqual(strip_nul({"a": "\x00", "b": ("\x00x",)}), {"a": "", "b": ("x",)})
        self.assertIsInstance(strip_nul(("a\x00",)), tuple)
        self.assertIsInstance(strip_nul(["a\x00"]), list)

    def test_what_holds_no_nul_comes_back_as_the_same_object(self):
        for value in ("abc", ["a", ("b", 1)], {"k": ["v"]}, ("a", None, 1.5), b"x\x00y", 3, None):
            self.assertIs(strip_nul(value), value)

    def test_bytes_and_other_types_are_left_alone(self):
        self.assertEqual(strip_nul({"blob": b"x\x00y", "n": 1, "f": 0.5, "t": True, "none": None}),
                         {"blob": b"x\x00y", "n": 1, "f": 0.5, "t": True, "none": None})


class DatabaseNulTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        install_nul_filter(self.engine)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_the_application_database_has_the_filter(self):
        self.assertTrue(len(database.engine.dispatch.before_cursor_execute) >= 1)
        self.assertFalse(len(create_engine("sqlite://").dispatch.before_cursor_execute))

    def test_an_orm_insert_an_update_and_a_bulk_insert_are_cleaned(self):
        self.db.add(Warehouse(code="W1", name="Lager\x00 Eins", status="active"))
        self.db.add_all([Warehouse(code="W2", name="Z\x00wei", status="active"), Warehouse(code="W3", name="D\x00\x00rei", status="active")])
        self.db.commit()
        self.assertEqual(dict(self.db.execute(select(Warehouse.code, Warehouse.name)).all()), {"W1": "Lager Eins", "W2": "Zwei", "W3": "Drei"})
        self.db.scalar(select(Warehouse).where(Warehouse.code == "W1")).name = "Neu\x00"
        self.db.commit()
        self.assertEqual(self.db.scalar(select(Warehouse.name).where(Warehouse.code == "W1")), "Neu")

    def test_a_lone_surrogate_becomes_the_replacement_character_before_the_driver_sees_it(self):
        """F-27: half an emoji cannot be encoded to UTF-8 — the driver raises, the caller gets a 500."""
        plain = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(plain)
        with self.assertRaises(Exception):
            with plain.begin() as c:
                c.execute(text("insert into warehouses (code, name, status) values ('W0', :n, 'active')"), {"n": "Lager \ud83d"})
        plain.dispose()
        self.db.add_all([Warehouse(code="W1", name="Lager \ud83d", status="active"), Warehouse(code="W2", name="\ude00 Zwei\x00", status="active"),
                         Warehouse(code="W3", name="Paar \U0001F600 bleibt", status="active")])
        self.db.commit()
        self.assertEqual(dict(self.db.execute(select(Warehouse.code, Warehouse.name)).all()),
                         {"W1": "Lager \ufffd", "W2": "\ufffd Zwei", "W3": "Paar \U0001F600 bleibt"})
        self.assertEqual(self.db.scalar(select(Warehouse.code).where(Warehouse.name == "Lager \ud83d")), "W1")

    def test_a_where_parameter_and_a_text_statement_are_cleaned_and_bytes_are_not(self):
        self.db.add(Warehouse(code="W1", name="Lager", status="active"))
        self.db.commit()
        self.assertEqual(self.db.scalar(select(Warehouse.code).where(Warehouse.name == "Lag\x00er")), "W1")
        self.db.execute(text("insert into file_blobs (filename, content_type, size, sha256, data, uploaded_by, created_at) "
                             "values (:f, 'x', 3, 'h', :d, 'u', '2026-01-01')"), {"f": "a\x00b.pdf", "d": b"x\x00y"})
        self.db.commit()
        blob = self.db.scalar(select(FileBlob))
        self.assertEqual((blob.filename, blob.data), ("ab.pdf", b"x\x00y"))

    def test_the_name_of_an_uploaded_file_is_cleaned(self):
        blob = store_bytes(self.db, b"%PDF-1.4 x", "a\x00b.pdf", "application/pdf", "tester")
        self.db.commit()
        self.assertEqual(self.db.get(FileBlob, blob.id).filename, "ab.pdf")

    def test_a_form_field_of_the_public_job_application_is_cleaned(self):
        app = FastAPI()
        app.include_router(website.public_router)
        app.dependency_overrides[get_db] = lambda: self.db

        async def post(**kw):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
                return await client.post("/api/v1/public/apply", **kw)
        fields = {"name": "Max\x00 Muster", "phone": "+49 170 12\x0034567", "consent": "true"}
        multipart = asyncio.run(post(data=fields, files={"cv": ("lebenslauf.pdf", b"%PDF-1.4 cv", "application/pdf")}))
        self.assertEqual(multipart.status_code, 201, multipart.text)
        urlencoded = asyncio.run(post(data={**fields, "name": "Eva\x00 Beispiel"}))
        self.assertEqual(urlencoded.status_code, 201, urlencoded.text)
        rows = self.db.execute(select(TalentPool.name, TalentPool.phone).order_by(TalentPool.id)).all()
        self.assertEqual(rows, [("Max Muster", "+49 170 1234567"), ("Eva Beispiel", "+49 170 1234567")])


class JournalNulTests(unittest.TestCase):
    """The working-time journal looks at an object before the database layer drops its NULs: it must journal what the column holds,
    else verify_chain calls a record edited directly in the database that nobody touched (a request the guard does not read)."""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        install_nul_filter(self.engine)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        time_audit.register()
        self.db.add(Employee(emp_no="E1", name="Ann", status="active"))
        self.db.commit()
        self.emp = self.db.scalars(select(Employee)).first()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_a_nul_in_a_tracked_record_is_journaled_as_the_column_holds_it(self):
        self.db.info["actor"] = ("hr1", "hr")
        ts = Timesheet(ts_no="T1", employee_id=self.emp.id, emp_no="E1", emp_name="Ann", work_date=date(2026, 6, 6),
                       warehouse_code="W1", start_time="08:00", end_time="16:00", hours=8.0, notes="ge\x00prüft", origin="manual")
        ev = ClockEvent(employee_id=self.emp.id, emp_name="Ann", work_date=date(2026, 6, 6), clock_type="in", clock_time="08:00:00",
                        warehouse_code="W1", break_objection="ich wider\x00spreche")
        self.db.add_all([ts, ev])
        self.db.commit()
        self.assertEqual((self.db.get(Timesheet, ts.id).notes, self.db.get(ClockEvent, ev.id).break_objection),
                         ("geprüft", "ich widerspreche"))
        check = time_audit.verify_chain(self.db)
        self.assertEqual((check["ok"], check["issues"]), (True, []))
        ts.notes = "noch\x00mal"                                  # an update takes the same way
        self.db.commit()
        check = time_audit.verify_chain(self.db)
        self.assertEqual((check["ok"], check["issues"]), (True, []))
        last = self.db.execute(text("SELECT snapshot FROM time_record_audit ORDER BY id DESC LIMIT 1")).scalar()
        self.assertNotIn("\\u0000", last)

    def test_a_lone_surrogate_in_a_tracked_record_is_journaled_as_the_column_holds_it(self):
        self.db.info["actor"] = ("hr1", "hr")
        ts = Timesheet(ts_no="T3", employee_id=self.emp.id, emp_no="E1", emp_name="Ann", work_date=date(2026, 6, 6),
                       warehouse_code="W1", start_time="08:00", end_time="16:00", hours=8.0, notes="halb \ud83d", origin="manual")
        self.db.add(ts)
        self.db.commit()
        self.assertEqual(self.db.get(Timesheet, ts.id).notes, "halb \ufffd")
        check = time_audit.verify_chain(self.db)
        self.assertEqual((check["ok"], check["issues"]), (True, []))

    def test_an_entry_written_before_the_cleaning_does_not_make_the_record_look_edited(self):
        """The journal is append-only: an entry written when a snapshot still held the NUL that the database dropped from the row
        stays as it is. The record is not 'edited directly in the database' for that."""
        self.db.info["actor"] = ("hr1", "hr")
        with mock.patch.object(time_audit, "clean_text", lambda value: value):          # the journal as the earlier release wrote it
            ts = Timesheet(ts_no="T9", employee_id=self.emp.id, emp_no="E1", emp_name="Ann", work_date=date(2026, 6, 6),
                           warehouse_code="W1", start_time="08:00", end_time="16:00", hours=8.0, notes="ge\x00prüft", origin="manual",
                           arbzg_flags="[\"a\\ud83d\"]")
            self.db.add(ts)
            self.db.commit()
        old = self.db.execute(text("SELECT snapshot FROM time_record_audit WHERE record_type = 'timesheet' ORDER BY id DESC LIMIT 1")).scalar()
        self.assertIn("\\u0000", old)                                                     # the old entry does hold it
        check = time_audit.verify_chain(self.db)
        self.assertEqual((check["ok"], check["issues"]), (True, []))
        self.db.get(Timesheet, ts.id).notes = "geändert"                                # and a real change after it is journaled as before
        self.db.commit()
        self.assertEqual(time_audit.verify_chain(self.db)["issues"], [])
        self.db.execute(text("UPDATE timesheets SET notes = 'am System vorbei' WHERE id = :i"), {"i": ts.id})
        self.db.commit()
        issues = time_audit.verify_chain(self.db)["issues"]                             # a change behind the system's back still shows
        self.assertEqual([i["problem"] for i in issues], ["record_differs"])

    def test_the_snapshot_of_an_object_has_no_nul(self):
        row = Timesheet(ts_no="T2", employee_id=1, emp_no="E1", emp_name="A\x00nn", work_date=date(2026, 6, 6), warehouse_code="W1",
                        notes="x\x00y")
        snap = time_audit.snapshot(row)
        self.assertEqual((snap["emp_name"], snap["notes"]), ("Ann", "xy"))


class IngestNulTests(unittest.TestCase):
    """Two rows of an import that differ only by a NUL are one row: the database drops the NUL, the key would collide."""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        install_nul_filter(self.engine)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False)()          # as the application's own sessions: nothing is flushed between rows
        self.db.add_all([Warehouse(code="W1", name="Essen"),
                         Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1")])
        self.db.commit()
        seed_operation_types(self.db)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def rows(self, ref_a, ref_b):
        return [{"工号": "E1", "日期": "2026-11-02", "作业类型": "贴标", "数量": 30, "作业单号": ref_a},
                {"工号": "E1", "日期": "2026-11-02", "作业类型": "贴标", "数量": 20, "作业单号": ref_b}]

    def test_a_pushed_batch_with_two_rows_that_differ_only_by_a_nul_creates_one_and_reports_one_duplicate(self):
        out = ingest_records(self.db, self.rows("B-0002", "B\x00-0002"), source="import", system="generic", default_warehouse="W1")
        self.db.commit()
        self.assertEqual((out["created"], out["duplicates"]), (1, 1))
        self.assertEqual(self.db.scalar(select(func.count()).select_from(OperationLog)), 1)

    def test_a_csv_with_a_nul_in_a_header_and_in_cells_is_read_clean(self):
        content = "工\x00号,日期,作业类型,数量,作业单号\nE1,2026-11-02,贴标,30,B-0002\nE1,2026-11-02,贴标,20,B\x00-0002\n\x00,,,,\n".encode("utf-8")
        rows = read_tabular_file("rows.csv", content)
        self.assertEqual(rows[0]["工号"], "E1")
        self.assertEqual({r["作业单号"] for r in rows if r.get("作业单号")}, {"B-0002"})
        self.assertEqual(len(rows), 2)                                           # a row of nothing but a NUL is an empty row
        out = ingest_records(self.db, rows, source="import", system="generic", default_warehouse="W1")
        self.assertEqual((out["created"], out["duplicates"]), (1, 1))


class CsvEncodingTests(unittest.TestCase):
    """A UTF-16 / UTF-32 file with a byte order mark is read as that, before the NULs are taken out: as latin-1 its mark would be the
    first characters of the first column name and the file would be read without it, silently."""
    TEXT = "external_ref;Datum;Personalnummer;Tätigkeit;Menge\nB-1;2026-11-02;E1;Etikettieren;320\nB-2;2026-11-02;E1;Etikettieren;450\n"

    def test_utf16_and_utf32_files_with_a_mark_are_read_with_every_column(self):
        for codec in ("utf-16", "utf-16-le-bom", "utf-16-be-bom", "utf-32"):
            if codec == "utf-16-le-bom":
                content = b"\xff\xfe" + self.TEXT.encode("utf-16-le")
            elif codec == "utf-16-be-bom":
                content = b"\xfe\xff" + self.TEXT.encode("utf-16-be")
            else:
                content = self.TEXT.encode(codec)
            rows = read_tabular_file("rows.csv", content)
            self.assertEqual(len(rows), 2, codec)
            self.assertEqual(list(rows[0]), ["external_ref", "Datum", "Personalnummer", "Tätigkeit", "Menge"], codec)
            self.assertEqual([r["Menge"] for r in rows], ["320", "450"], codec)

    def test_utf32_files_read_a_character_outside_the_basic_plane_both_ways(self):
        text = "external_ref;Notiz\nB-1;Etikett 😀 ok\n"
        for content in (text.encode("utf-32"), b"\x00\x00\xfe\xff" + text.encode("utf-32-be"), b"\xff\xfe\x00\x00" + text.encode("utf-32-le")):
            rows = read_tabular_file("rows.csv", content)
            self.assertEqual((list(rows[0]), rows[0]["Notiz"]), (["external_ref", "Notiz"], "Etikett 😀 ok"), content[:4])
        rows = read_tabular_file("rows.csv", b"\xff\xfe" + text.encode("utf-16-le"))      # UTF-16 keeps the pair of units
        self.assertEqual(rows[0]["Notiz"], "Etikett 😀 ok")

    def test_other_encodings_are_read_as_before(self):
        for codec in ("utf-8", "utf-8-sig", "gb18030"):
            rows = read_tabular_file("rows.csv", self.TEXT.encode(codec))
            self.assertEqual(list(rows[0])[0], "external_ref", codec)
            self.assertEqual(rows[1]["Tätigkeit"], "Etikettieren", codec)
        rows = read_tabular_file("rows.csv", "工号,日期\nE1,2026-11-02\n".encode("gb18030"))
        self.assertEqual(rows[0]["工号"], "E1")

    def test_a_broken_utf16_file_is_refused_not_read_as_latin1(self):
        with self.assertRaises(ValueError):
            read_tabular_file("rows.csv", b"\xff\xfe" + self.TEXT.encode("utf-16-le")[:-1])      # an odd number of bytes
        with self.assertRaises(ValueError):
            read_tabular_file("rows.csv", self.TEXT.encode("utf-32")[:-1])


class PostgresNulTests(unittest.TestCase):
    def test_postgresql_refuses_a_nul_and_the_filter_makes_it_a_clean_row(self):
        schema = f"t_f26_{uuid.uuid4().hex[:10]}"
        url = "postgresql+psycopg2://" + PG_URL[len("postgresql://"):] if PG_URL.startswith("postgresql://") else PG_URL
        try:
            admin = create_engine(url, connect_args={"connect_timeout": 3})
            with admin.begin() as c:
                c.execute(text(f'CREATE SCHEMA "{schema}"'))
        except Exception as exc:  # noqa: BLE001 — no PostgreSQL here; the SQLite cases above remain
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        args = {"connect_timeout": 3, "options": f"-csearch_path={schema}"}
        plain, filtered = create_engine(url, connect_args=args), create_engine(url, connect_args=args)
        install_nul_filter(filtered)
        try:
            with plain.begin() as c:
                c.execute(text("create table t (v text, b bytea)"))
            with self.assertRaises(Exception):   # the driver: "A string literal cannot contain NUL (0x00) characters"
                with plain.begin() as c:
                    c.execute(text("insert into t (v) values (:v)"), {"v": "a\x00b"})
            insert = text("insert into t (v, b) values (:v, :b)")
            with filtered.begin() as c:
                c.execute(insert, {"v": "a\x00b", "b": b"x\x00y"})
                c.execute(insert, [{"v": "c\x00d", "b": b"1"}, {"v": "e\x00\x00f", "b": b"2"}])
                c.execute(text("insert into t (v) select unnest(cast(:arr as text[]))"), {"arr": ["g\x00h", "i"]})
            with filtered.connect() as c:
                rows = c.execute(text("select v, b from t order by v")).all()
                self.assertEqual(c.execute(text("select count(*) from t where v = :v"), {"v": "a\x00b"}).scalar(), 1)
            self.assertEqual([r[0] for r in rows], ["ab", "cd", "ef", "gh", "i"])
            self.assertEqual(bytes(rows[0][1]), b"x\x00y")                           # file contents are not text: kept
            with self.assertRaises(Exception):   # the driver: half an emoji cannot be encoded to UTF-8
                with plain.begin() as c:
                    c.execute(text("insert into t (v) values (:v)"), {"v": "x\ud83dy"})
            with filtered.begin() as c:
                c.execute(text("insert into t (v) values (:v)"), {"v": "x\ud83dy"})
            with filtered.connect() as c:
                self.assertEqual(c.execute(text("select v from t where v like 'x%'")).scalar(), "x\ufffdy")
        finally:
            plain.dispose()
            filtered.dispose()
            with admin.begin() as c:
                c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


if __name__ == "__main__":
    unittest.main()
