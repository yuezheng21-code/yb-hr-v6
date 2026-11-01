"""知识库: the Markdown renderer, the catalogue, document reads and the new operational templates."""
import unittest
from unittest import mock

from fastapi import HTTPException

from backend.routers import knowledge as K
from backend.seed.group_templates import TEMPLATES as GROUP
from backend.seed.customer_templates import TEMPLATES as CUSTOMER
from backend.seed.ops_templates import TEMPLATES as OPS
from backend.seed.templates import TEMPLATES as HR
from backend.services.doc_render import fields_of, fill
from backend.services.markdown_lite import render

SAMPLE = """# Title <script>

Intro with **bold**, *it* and `code` and a [link](https://example.org/x).

## 一、表格
| A | B |
|---|---|
| 1 | **2** |

## 二、列表
- one
- two
  - nested
1. first
2. second

> quoted

---
"""


class KnowledgeTests(unittest.TestCase):
    def test_markdown_renderer(self):
        html, toc = render(SAMPLE)
        self.assertIn('<h1 id="title-script">Title &lt;script&gt;</h1>', html)   # escaped, never raw
        self.assertIn("<b>bold</b>", html)
        self.assertIn("<i>it</i>", html)
        self.assertIn("<code>code</code>", html)
        self.assertIn('<a href="https://example.org/x"', html)
        self.assertIn("<table><thead><tr><th>A</th><th>B</th></tr></thead><tbody><tr><td>1</td><td><b>2</b></td></tr></tbody></table>", html)
        self.assertIn("<ul><li>one</li><li>two<ul><li>nested</li></ul></li></ul>", html)
        self.assertIn("<ol><li>first</li><li>second</li></ol>", html)
        self.assertIn("<blockquote>quoted</blockquote>", html)
        self.assertIn("<hr>", html)
        self.assertEqual([t["text"] for t in toc], ["一、表格", "二、列表"])

    def test_catalogue_and_document(self):
        hr = mock.Mock(role="hr")
        cat = K.catalogue(None, hr)
        keys = {d["key"] for d in cat["docs"]}
        self.assertIn("casual_three", keys)
        self.assertIn("group_no_entity", keys)
        missing = [d for d in cat["docs"] if not d["available"]]
        self.assertEqual(missing, [], f"catalogue points at files that do not exist: {[d['file'] for d in missing]}")
        self.assertTrue(all(d["category"] in {x[0] for x in K.CATEGORIES} for d in cat["docs"]))
        found = K.catalogue("Minijob", hr)["docs"]
        self.assertTrue(any(d["key"] == "casual_three" for d in found))
        doc = K.document("casual_three", hr)
        self.assertIn("<table>", doc["html"])
        self.assertTrue(any("Minijob" in t["text"] for t in doc["toc"]))
        self.assertIn("RAHMEN_KURZFRISTIG", doc["templates"])
        with self.assertRaises(HTTPException):
            K.document("nope", hr)
        with self.assertRaises(HTTPException):
            K.document("../etc/passwd", hr)
        with self.assertRaises(HTTPException):
            K.catalogue(None, mock.Mock(role="worker"))

    def test_catalogue_templates_exist(self):
        codes = {t["code"] for t in [*HR, *GROUP, *OPS, *CUSTOMER]}
        self.assertEqual(len(codes), len(HR) + len(GROUP) + len(OPS) + len(CUSTOMER), "template codes must be unique")
        self.assertTrue(all(t["category"] == "group" and t["code"].startswith("KUNDE_") for t in CUSTOMER))
        for c in K.CATALOG:
            for code in c[6]:
                self.assertIn(code, codes, f"{c[0]} refers to unknown template {code}")

    def test_ops_templates_render(self):
        ops = {t["code"]: t for t in OPS}
        # a letter to the tax office needs no counterparty: everything comes from the entity or the form
        stundung = ops["FINANZAMT_STUNDUNG"]
        self.assertFalse(any(f["key"].startswith("counterparty.") for f in fields_of(stundung["body"])))
        ctx = {"entity.name": "Yuan Bo GmbH", "entity.address": "Yuanstr. 1", "entity.representative": "GF", "today": "31.10.2026"}
        values = {f["key"]: "x" for f in fields_of(stundung["body"]) if not f["auto"]}
        text, missing = fill(stundung["body"], ctx, values)
        self.assertEqual(missing, [])
        self.assertIn("§ 222 AO", text)
        # an employee form renders with the personnel context
        decl = ops["ERKLAERUNG_KURZFRISTIG"]
        ctx = {"company.name": "Yuan Bo GmbH", "company.address": "Yuanstr. 1", "employee.name": "A", "employee.birth_date": "01.01.2000",
               "employee.address": "Weg 1", "employee.emp_no": "E1", "today": "31.10.2026"}
        values = {f["key"]: "70" for f in fields_of(decl["body"]) if not f["auto"]}
        text, missing = fill(decl["body"], ctx, values)
        self.assertEqual(missing, [])
        self.assertIn("70 Arbeitstage", text)
        self.assertEqual({t["category"] for t in OPS if t["code"].startswith(("KUNDE_", "FINANZAMT_"))}, {"group"})
        self.assertTrue(all(t["category"] in {"other", "certificate"} for t in OPS if t["code"] in ("ERKLAERUNG_KURZFRISTIG", "ERKLAERUNG_MINIJOB", "UNTERWEISUNG_NACHWEIS", "MITTEILUNG_LOHNVERZUG", "VORSORGE_ANGEBOT")))


if __name__ == "__main__":
    unittest.main()
