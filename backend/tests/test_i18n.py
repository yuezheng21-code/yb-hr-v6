"""界面翻译: templating of numbers, dictionary, run-time reports, admin edits, AI batch translation with a mocked
provider, import / export, seed of the extracted strings and core translations."""
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.ui_translation import UiSource, UiTranslation
from backend.models.user import User
from backend.routers import i18n as I


class I18nTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.db.add_all([self.admin, self.fin])
        self.db.commit()
        I.invalidate()
        mock.patch.dict(os.environ, {}, clear=False).start()
        for k in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "ASSISTANT_PROVIDER"):
            os.environ.pop(k, None)

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def test_templated(self):
        self.assertEqual(I.templated("本月在审 3 条 · 2026-10"), "本月在审 {0} 条 · {1}")
        self.assertEqual(I.templated("保存"), "保存")

    def test_seed_loads_strings_and_core(self):
        r = I.seed(self.db)
        self.db.commit()
        self.assertGreater(r["sources"], 3000)
        self.assertGreater(r["translations"], 300)
        d = I.dictionary(self.db, "en")
        self.assertEqual(d["保存"], "Save")
        self.assertEqual(I.dictionary(self.db, "ar")["取消"], "إلغاء")
        self.assertEqual(I.seed(self.db), {"sources": 0, "translations": 0})       # idempotent
        core = json.loads((Path(I.SEED_DIR) / "ui_translations_core.json").read_text(encoding="utf-8"))
        self.assertTrue(all(set(v) >= {"en", "de", "ar"} for v in core.values()), "every core string needs en/de/ar")

    def test_report_and_admin_edit(self):
        r = I.report(I.ReportIn(texts=["本月在审 12 条", "Only latin", "本月在审 7 条"], page="/finance"), self.fin, self.db)
        self.assertEqual(r["added"], 1)
        src = self.db.scalar(select(UiSource).where(UiSource.text == "本月在审 {0} 条"))
        self.assertEqual((src.origin, src.hits, src.page), ("runtime", 2, "/finance"))
        with self.assertRaises(HTTPException):
            I.stats(self.fin, self.db)
        rows = I.entries("en", None, True, 200, self.admin, self.db)
        self.assertTrue(any(r["source"] == "本月在审 {0} 条" and r["text"] is None for r in rows))
        I.put_entry(I.EntryIn(source_id=src.id, lang="en", text="{0} pending this month"), self.admin, self.db)
        self.assertEqual(I.dictionary(self.db, "en")["本月在审 {0} 条"], "{0} pending this month")
        st = I.stats(self.admin, self.db)
        self.assertEqual((st["languages"]["en"]["translated"], st["languages"]["en"]["approved"]), (1, 1))
        self.assertIsNone(st["provider"])

    def test_runtime_only_publishes_reviewed_translations(self):
        self.db.add(UiSource(text="测试词", origin="source"))
        self.db.commit()
        source = self.db.scalar(select(UiSource).where(UiSource.text == "测试词"))
        self.db.add(UiTranslation(source_id=source.id, lang="en", text="Draft text", approved=False))
        self.db.commit()
        # Admin export includes drafts, while runtime must not share that cache entry.
        self.assertEqual(I.export("en", self.admin, self.db)["测试词"], "Draft text")
        self.assertNotIn("测试词", I.get_dictionary("en", self.fin, self.db)["entries"])
        I.put_entry(I.EntryIn(source_id=source.id, lang="en", text="Reviewed text", approved=True), self.admin, self.db)
        self.assertEqual(I.get_dictionary("en", self.fin, self.db)["entries"]["测试词"], "Reviewed text")
        I.put_entry(I.EntryIn(source_id=source.id, lang="en", text="Under review", approved=False), self.admin, self.db)
        self.assertNotIn("测试词", I.get_dictionary("en", self.fin, self.db)["entries"])
        self.assertEqual(I.export("en", self.admin, self.db)["测试词"], "Under review")

    def test_runtime_rejects_unsupported_language(self):
        with self.assertRaises(HTTPException) as caught:
            I.get_dictionary("xx", self.fin, self.db)
        self.assertEqual(caught.exception.status_code, 404)

    def test_batch_translate_with_provider(self):
        for t in ("保存", "取消", "本月在审 {0} 条"):
            self.db.add(UiSource(text=t, origin="source"))
        self.db.commit()
        with self.assertRaises(HTTPException):
            I.translate_missing(I.TranslateIn(langs=["en"]), self.admin, self.db)      # no provider configured
        answers = {"en": {"保存": "Save", "取消": "Cancel", "本月在审 {0} 条": "{0} pending this month"}, "de": {"保存": "Speichern"}}
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "g"}), \
                mock.patch("backend.services.ai_provider.translate_batch", side_effect=lambda texts, lang: (answers[lang], "gemini-2.5-flash")):
            r = I.translate_missing(I.TranslateIn(langs=["en", "de"]), self.admin, self.db)
        self.assertEqual((r["provider"], r["done"]), ("gemini", {"en": 3, "de": 1}))
        row = self.db.scalar(select(UiTranslation).where(UiTranslation.lang == "en", UiTranslation.text == "Save"))
        self.assertEqual((row.provider, row.approved), ("ai:gemini-2.5-flash", False))
        self.assertEqual(I.dictionary(self.db, "en")["本月在审 {0} 条"], "{0} pending this month")
        # a rate limit stops the run and says where
        from backend.services.ai_provider import ProviderError
        self.db.add(UiSource(text="新词", origin="runtime"))
        self.db.commit()
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "g"}), \
                mock.patch("backend.services.ai_provider.translate_batch", side_effect=ProviderError("Gemini 429")):
            r = I.translate_missing(I.TranslateIn(langs=["en"]), self.admin, self.db)
        self.assertEqual(r["done"], {"en": 0})
        self.assertIn("429", r["note"])
        # export / import round trip
        out = I.export("en", self.admin, self.db)
        self.assertEqual(out["保存"], "Save")
        r = I.import_entries(I.ImportIn(lang="de", entries={"取消": "Abbrechen", "本月在审 5 条": "{0} offen"}), self.admin, self.db)
        self.assertEqual(r["imported"], 2)
        self.assertEqual(I.dictionary(self.db, "de")["本月在审 {0} 条"], "{0} offen")


if __name__ == "__main__":
    unittest.main()

