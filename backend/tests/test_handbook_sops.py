"""现场基础教材 (backend/seed/handbook_sops.py): 18 chapters seeded into the SOP library as templates in the 「教材」 format.

· Seeded once per code, unpublished, inactive, by the template author: workers see nothing until an editor publishes.
· The body is shenyisop-v1 with a "handbook" key; the list / draft / published views hand it to the reader.
· An editor's save keeps and validates the handbook; a broken one is refused.
· Every figure the data names exists in the front end's figure module."""
import asyncio
import json
import re
import unittest
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.personnel import SopDocument
from backend.models.qualification import SopRevision
from backend.models.system_setting import SystemSetting
from backend.models.user import User
from backend.routers import personnel, sop_revisions as sop_api
from backend.seed import handbook_sops as hb
from backend.services import sop_revisions as sr

FIGURES = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "handbook" / "figures.js"


class HandbookSopTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.qa = User(username="qa", password_hash="x", display_name="QA Lead", role="hr")
        self.worker = User(username="w1", password_hash="x", display_name="Ann", role="worker")
        db.add_all([self.qa, self.worker])
        db.commit()
        self.added = hb.seed_handbook_sop_templates(db)
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def doc(self, code="SOP-HB-01") -> SopDocument:
        return self.db.scalar(select(SopDocument).where(SopDocument.code == code))

    def save(self, sop, content, is_active=True):
        return asyncio.run(personnel.update_sop(sop.id, title=sop.title, category=sop.category, language=sop.language,
                                                warehouse_code=None, description=sop.description, content=content,
                                                version="1.0", required=False, is_active=is_active, file=None, code=None,
                                                user=self.qa, db=self.db))

    def test_chapters_are_seeded_once_as_unpublished_templates(self):
        codes = hb.template_codes()
        self.assertEqual((len(codes), self.added), (18, 18))
        self.assertEqual(codes[0], "SOP-HB-01")
        rows = self.db.scalars(select(SopDocument).where(SopDocument.code.in_(codes))).all()
        self.assertEqual(len(rows), 18)
        self.assertTrue(all(sr.is_template(s) and not s.is_active and not s.required for s in rows))
        self.assertEqual(self.db.scalar(select(func.count(SopRevision.id))), 0)
        self.assertEqual(hb.seed_handbook_sop_templates(self.db), 0)
        self.assertEqual(sorted(json.loads(self.db.get(SystemSetting, hb.MARKER_KEY).value)), sorted(codes))
        self.assertEqual({s.category for s in rows}, {"safety", "process", "quality", "onboarding"})
        self.assertEqual(self.doc("SOP-HB-14").category, "safety")   # 逃生通道和消防标志

    def test_every_chapter_is_a_valid_sop_body_with_a_valid_handbook(self):
        for ch in hb.chapters():
            body = json.loads(hb.content_json(ch))
            self.assertEqual(body["format"], "shenyisop-v1")
            self.assertTrue(1 <= len(body["steps"]) <= 100, ch["id"])
            self.assertTrue(all(s["title"].strip() and s["instruction"].strip() for s in body["steps"]), ch["id"])
            self.assertEqual(len({s["key"] for s in body["steps"]}), len(body["steps"]))
            self.assertTrue(set(body["audience_roles"]) <= personnel.SOP_TARGET_ROLES)
            self.assertIsNone(hb.validate_handbook(body["handbook"]), ch["id"])
            # every chapter says which real photos are still missing and gives the three-language terms
            kinds = [b[0] for b in ch["blocks"]]
            self.assertIn("terms", kinds, ch["id"])
            self.assertIn("photo", kinds, ch["id"])

    def test_workers_see_nothing_until_an_editor_publishes(self):
        self.assertEqual(personnel.list_sop(self.worker, self.db), [])
        listed = {s["code"]: s for s in personnel.list_sop(self.qa, self.db)}
        self.assertEqual(len(listed), 18)
        first = listed["SOP-HB-01"]
        self.assertTrue(first["unpublished"] and first["template"])
        self.assertEqual(first["handbook"]["id"], "ctn")
        sop = self.doc()
        self.save(sop, sop.content)
        rev = sop_api.publish_sop(sop.id, sop_api.PublishIn(change_class="major", note="审核后首次发布"), self.qa, self.db)
        self.assertEqual((rev["revision_no"], rev["sop_code"]), (1, "SOP-HB-01"))
        mine = personnel.list_sop(self.worker, self.db)
        self.assertEqual([s["code"] for s in mine], ["SOP-HB-01"])
        self.assertEqual(mine[0]["handbook"]["blocks"][0][0], "p")
        personnel.ack_sop(sop.id, self.worker, self.db)
        self.assertTrue(personnel.list_sop(self.worker, self.db)[0]["acked"])

    def test_an_editor_can_change_the_handbook_and_a_broken_one_is_refused(self):
        sop = self.doc("SOP-HB-07")
        body = json.loads(sop.content)
        body["handbook"]["blocks"].insert(0, ["tip", "客户 X：每箱加贴一张内部批次标签"])
        self.save(sop, json.dumps(body, ensure_ascii=False))
        self.assertIn("客户 X", self.doc("SOP-HB-07").content)
        for broken in ({"blocks": []}, {"blocks": [["script", "x"]]}, {"blocks": [["p", 1]]}, {"blocks": [["fig", "../x", {}, ""]]},
                       {"blocks": [["src", [["坏链接", "javascript:alert(1)"]]]]}, "text"):
            bad = dict(body, handbook=broken)
            with self.assertRaises(HTTPException) as ctx:
                self.save(sop, json.dumps(bad, ensure_ascii=False))
            self.assertEqual(ctx.exception.status_code, 400, broken)
        # an ordinary SOP has no handbook and is saved as before
        plain = dict(body)
        plain.pop("handbook")
        self.save(sop, json.dumps(plain, ensure_ascii=False))
        self.assertNotIn("handbook", json.loads(self.doc("SOP-HB-07").content))

    def test_every_figure_named_in_the_data_exists_in_the_front_end(self):
        source = FIGURES.read_text(encoding="utf-8")
        drawn = set(re.findall(r"^F\.([a-z0-9]+)\s*=", source, re.M))
        named = {b[1] for ch in hb.chapters() for b in ch["blocks"] if b[0] == "fig"}
        self.assertTrue(named)
        self.assertEqual(named - drawn, set())


if __name__ == "__main__":
    unittest.main()
