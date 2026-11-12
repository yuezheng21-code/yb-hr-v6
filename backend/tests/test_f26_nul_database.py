"""F-26, the database layer: every string bound to a statement loses its NUL before the driver sees it (PostgreSQL refuses it with
an error, the caller gets a 500) — whatever way the text came in: JSON, a form, an uploaded file's name, an imported cell."""
import asyncio
import os
import unittest
import uuid

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend import database
from backend.database import Base, get_db, install_nul_filter
from backend.models.dispatch import TalentPool
from backend.models.personnel import FileBlob
from backend.models.warehouse import Warehouse
from backend.nul import strip_nul
from backend.routers import website
from backend.services.file_store import store_bytes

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
        finally:
            plain.dispose()
            filtered.dispose()
            with admin.begin() as c:
                c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


if __name__ == "__main__":
    unittest.main()
