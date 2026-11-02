"""The SOP revision guard on PostgreSQL never holds up a start (live database; skipped when none is reachable).

Finding (review of the P0 work hub fixes): init_db ran DROP TRIGGER + CREATE TRIGGER on sop_revisions at every start.
DROP TRIGGER takes ACCESS EXCLUSIVE, so during a rolling deploy the new instance waited behind every open reader of
sop_revisions (the old instance, a report) and the start hung. Now the function is replaced every time, the trigger is
only created when pg_trigger has none, under a lock timeout in a savepoint; a timeout is logged and the start goes on.

Database: HR_TEST_PG_URL, else postgresql://hr:hr@localhost/hrtest; everything happens in a scratch schema that is
dropped afterwards."""
import os
import time
import unittest
import uuid
from unittest import mock

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from backend import database

PG_URL = os.environ.get("HR_TEST_PG_URL", "postgresql://hr:hr@localhost/hrtest")


def _url(url: str) -> str:
    return "postgresql+psycopg2://" + url[len("postgresql://"):] if url.startswith("postgresql://") else url


class SopGuardPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = f"t_sopguard_{uuid.uuid4().hex[:10]}"
        try:
            cls.admin = create_engine(_url(PG_URL), connect_args={"connect_timeout": 3})
            with cls.admin.begin() as c:
                c.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        except Exception as exc:  # noqa: BLE001 — no PostgreSQL here: the SQLite / DDL checks in test_qualification remain
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        # the starting instance: a statement timeout turns a hang (the old DROP TRIGGER) into a failure
        cls.engine = create_engine(_url(PG_URL), connect_args={"connect_timeout": 3,
                                                               "options": f"-csearch_path={cls.schema} -cstatement_timeout=4000"})
        cls.other = create_engine(_url(PG_URL), connect_args={"connect_timeout": 3, "options": f"-csearch_path={cls.schema}"})
        with cls.engine.begin() as c:
            c.execute(text("CREATE TABLE sop_revisions (id SERIAL PRIMARY KEY, content TEXT NOT NULL)"))
            c.execute(text("INSERT INTO sop_revisions (content) VALUES ('v1')"))

    @classmethod
    def tearDownClass(cls):
        for e in (cls.engine, cls.other):
            e.dispose()
        with cls.admin.begin() as c:
            c.execute(text(f'DROP SCHEMA "{cls.schema}" CASCADE'))
        cls.admin.dispose()

    def triggers(self) -> list:
        with self.engine.connect() as c:
            return c.execute(text("SELECT tgname FROM pg_trigger WHERE tgrelid = 'sop_revisions'::regclass "
                                  "AND NOT tgisinternal")).scalars().all()

    def install(self) -> float:
        started = time.monotonic()
        with self.engine.begin() as c:
            database.install_sop_revision_guards(c)
            # the start's transaction goes on after the guard, without the guard's lock timeout
            self.lock_timeout_after = c.execute(text("SHOW lock_timeout")).scalar()
        return time.monotonic() - started

    def test_start_with_an_open_reader_does_not_wait(self):
        self.install()
        self.assertEqual(self.triggers(), ["trg_sop_revisions_immutable"])
        with self.other.connect() as reader:     # an open reader (ACCESS SHARE) of the old instance during a deploy
            tx = reader.begin()
            reader.execute(text("SELECT content FROM sop_revisions")).all()
            self.assertLess(self.install(), 2.0)   # before: DROP TRIGGER waited for the reader (statement timeout)
            tx.rollback()
        self.assertEqual(self.triggers(), ["trg_sop_revisions_immutable"])
        with self.assertRaises(DBAPIError) as ctx, self.engine.begin() as c:
            c.execute(text("UPDATE sop_revisions SET content = 'changed'"))
        self.assertIn("不能修改", str(ctx.exception))

    def test_a_missing_trigger_behind_a_writer_is_logged_and_the_start_goes_on(self):
        with self.engine.begin() as c:
            c.execute(text("DROP TRIGGER IF EXISTS trg_sop_revisions_immutable ON sop_revisions"))
        with self.other.connect() as writer, mock.patch.object(database, "SOP_GUARD_LOCK_TIMEOUT", "300ms"), \
                mock.patch("builtins.print") as printed:
            tx = writer.begin()
            writer.execute(text("INSERT INTO sop_revisions (content) VALUES ('v2')"))   # ROW EXCLUSIVE until commit
            self.assertLess(self.install(), 2.0)
            tx.commit()
        self.assertEqual(self.triggers(), [])
        self.assertIn("SOP 版本保护触发器这次没能装上", printed.call_args[0][0])
        self.assertEqual(self.lock_timeout_after, "0")
        self.install()                      # the next start creates it
        self.assertEqual(self.triggers(), ["trg_sop_revisions_immutable"])
        self.assertEqual(self.lock_timeout_after, "0")


if __name__ == "__main__":
    unittest.main()
