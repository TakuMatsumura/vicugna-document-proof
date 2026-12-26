"""S06 export profiles. Fixtures contain only synthetic public fields."""

import sys
import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from tests.test_fields import DEMO, file_input, request, rule, run
from tests.test_publication import publication
from vicugna_proof.contracts import ContractError, validate_request


def studio_request(path):
    spec = rule("out", "deadline", "登録期限", "date", "2027-04-12")
    spec["rowKey"] = {"label": "ID", "value": "EVT-07"}
    return request([file_input("out", path)], [spec])


class StudioContract(unittest.TestCase):
    def test_html_requires_grant(self):
        req = studio_request(Path("missing.html"))
        validate_request(req)
        self.assertEqual(run(req, {}, 3)["unverified"][0]["reason"], "reader-unavailable")
        doc = dict(req["inputs"][0], text="<p>登録期限　2027年4月12日</p>")
        doc.pop("inputRef")
        with self.assertRaisesRegex(ContractError, "schema-invalid"):
            validate_request(request([doc], req["rules"]))


@unittest.skipUnless(sys.platform == "linux", "requires isolated file reader")
class StudioFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_word_record_boundaries(self):
        path = self.root / "list.docx"
        doc = Document()

        def row(key, date):
            title = doc.add_paragraph(f"ID　{key}")
            outline = OxmlElement("w:outlineLvl")
            outline.set(qn("w:val"), "2")
            title._p.get_or_add_pPr().append(outline)
            if date:
                doc.add_paragraph(f"登録期限　{date}")
            doc.save(path)

        row("EVT-08", "2027年4月18日")
        row("EVT-07", "2027年4月12日")
        result = run(studio_request(path), {"out": path}, 0)
        self.assertEqual(result["matches"][0]["actual"]["location"], {"kind": "paragraph", "number": 4})
        row("EVT-07", None)
        row("EVT-09", "2027年4月12日")
        self.assertEqual(run(studio_request(path), {"out": path}, 3)["matches"], [])

    def test_editor_html_text_and_hidden_markup(self):
        path = self.root / "list.html"
        # Same publication preamble as ALPACA-editor. Style changes must fail closed.
        html = """<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8"/><title>提出資料</title>
<style>
body{max-width:46rem;margin:3rem auto;padding:0 2rem;color:#153449;font:16px/1.8 sans-serif}
h1{border-bottom:2px solid #18766c;padding-bottom:.4em;font-size:1.5rem}
table{border-collapse:collapse;width:100%}
td,th{padding:.7em;border-bottom:1px solid #b8cdd2;vertical-align:top}
dt,th{color:#126258;font-weight:bold;text-align:left}
dt,dd,th,td{white-space:pre-wrap;overflow-wrap:anywhere}
dd{margin:0 0 1.4em}
</style></head><body><h1>提出資料</h1>
<dl><dt>案件</dt><dd> A &amp; B </dd></dl>
</body></html>"""
        entries = [("案件", " A & B ")]
        path.write_text(html, encoding="utf-8")
        req = publication(path, "list", entries)
        self.assertEqual(run(req, {"out": path}, 0)["matches"][0]["actual"]["value"], " A & B ")
        for before, after in (
            ("dd{margin", "dd{display:none;margin"),
            ("<dd>", "<dd style='opacity:0'>"),
            ("<dd>", "<dd><script></script>"),
            ("<dd>", "<dd><img src='file:///local'/>"),
        ):
            with self.subTest(after=after):
                path.write_text(html.replace(before, after), encoding="utf-8")
                bad = publication(path, "list", entries)
                self.assertEqual(run(bad, {"out": path}, 3)["matches"], [])

    def test_print_rejects_hidden_replaced_overlaid_and_clipped_text(self):
        # A Chromium producer string must not make arbitrary painting safe.
        path = self.root / "print.pdf"
        prefix = "0.75 0 0 -0.75 0 300 cm q 0 0 350 360 re W* n q 1 0 0 1 0 0 cm 0 0 0 rg "
        line = "BT /F4 14 Tf 1 0 0 -1 8 40 Tm <01020304> Tj ET "
        for attack in (
            "3 Tr " + line,
            "/Span <</ActualText (wrong)>> BDC " + line + "EMC ",
            line + "0 0 100 100 re f ",
            "0 0 10 10 re W* n " + line,
        ):
            with self.subTest(attack=attack):
                writer = PdfWriter()
                writer.add_metadata({"/Producer": "Skia/PDF test"})
                page = writer.add_page(PdfReader(DEMO / "fixtures" / "order.pdf").pages[0])
                stream = DecodedStreamObject()
                stream.set_data((prefix + attack + "Q Q").encode())
                page[NameObject("/Contents")] = writer._add_object(stream)
                writer.write(path)
                result = run(studio_request(path), {"out": path}, 3)
                self.assertIn(result["unverified"][0]["reason"], ("unreliable-text", "visual-content"))
