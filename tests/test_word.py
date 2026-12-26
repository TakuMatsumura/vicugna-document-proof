"""WordprocessingML resaves. All documents are generated locally for these tests."""

import io
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from tests.test_fields import run
from tests.test_publication import make_word, publication
from tests.test_studio import studio_request
from vicugna_proof.sources import extract_binary


def mark(tag, **attrs):
    node = OxmlElement("w:" + tag)
    for key, value in attrs.items():
        node.set(qn("w:" + key), value)
    return node


def replace_part(data, name, change):
    out = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as source, ZipFile(out, "w") as target:
        for part in source.namelist():
            if part != name:
                target.writestr(part, source.read(part))
            elif change:
                edited = change(source.read(part))
                assert edited != source.read(part)
                target.writestr(part, edited)
    return out.getvalue()


def split_value(paragraph, value, identity="1"):
    paragraph._p.set(qn("w:rsidR"), "00112233")
    paragraph._p.append(mark("bookmarkStart", id=identity, name="value" + identity))
    paragraph.add_run(value[:3])
    paragraph._p.append(mark("proofErr", type="spellStart"))
    second = paragraph.add_run()
    second._r.append(mark("lastRenderedPageBreak"))
    second.add_text(value[3:])
    paragraph._p.append(mark("proofErr", type="spellEnd"))
    paragraph._p.append(mark("bookmarkEnd", id=identity))


@unittest.skipUnless(sys.platform == "linux", "isolated document reader requires Linux")
class WordResaves(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "再保存 サンプル.docx"

    def inspect(self, req, code):
        before = self.path.read_bytes()
        result = run(req, {"out": self.path}, code)
        self.assertEqual(self.path.read_bytes(), before)
        return result

    def test_table_additional_paragraphs_and_replaced_bytes(self):
        entries = [("機能要件 1", " 予約変更は前日まで。 ")]
        document = Document()
        document.add_paragraph("提出資料")
        name, value = document.add_table(rows=1, cols=2).rows[0].cells
        name.text = entries[0][0]
        split_value(value.paragraphs[0], entries[0][1])
        value.add_paragraph()
        document.add_paragraph()
        document.save(self.path)
        first = publication(self.path, "table", entries)
        hit = self.inspect(first, 0)["matches"][0]["actual"]
        self.assertEqual(hit["value"], entries[0][1])
        self.assertEqual(hit["location"], {"kind": "cell", "table": 1, "row": 1, "column": 2})
        value.paragraphs[0].runs[1].text = "変更は当日まで。 "
        document.save(self.path)
        self.assertEqual(self.inspect(first, 3)["unverified"][0]["reason"], "source-changed")
        new = publication(self.path, "table", entries)
        self.assertNotEqual(first["inputSetSha256"], new["inputSetSha256"])
        self.assertEqual(self.inspect(new, 1)["findings"][0]["actual"]["value"], " 予約変更は当日まで。 ")

    def test_paragraph_numbers_include_empty_separators(self):
        entries = [("番号", "EVT-07"), ("登録期限", "2027年4月12日")]
        document = Document()
        document.add_paragraph("提出資料")
        document.add_paragraph()
        for index, (label, value) in enumerate(entries, 3):
            document.add_paragraph(label)
            split_value(document.add_paragraph(), value, str(index))
        document.add_paragraph()
        body = document._element.body
        body.insert(0, mark("bookmarkStart", id="2", name="section"))
        body.insert(2, mark("bookmarkEnd", id="2"))
        document.save(self.path)
        result = self.inspect(publication(self.path, "list", entries), 0)
        self.assertEqual([r["actual"]["location"]["number"] for r in result["matches"]], [4, 6])

    def test_empty_value_is_not_a_separator(self):
        doc = Document()
        for value in ("提出資料", "番号", "", "別欄", "EVT-07"):
            doc.add_paragraph(value)
        doc.save(self.path)
        checked = self.inspect(publication(self.path, "list", [("番号", "EVT-07")]), 3)
        self.assertEqual(checked["matches"], [])
        self.assertEqual(checked["unverified"][0]["reason"], "invalid-value")

    def test_studio_heading_level_inherited_from_paragraph_style(self):
        doc = Document()
        style = doc.styles.add_style("行の先頭", WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = doc.styles["Heading 3"]
        doc.add_heading("研修会", level=1)
        for row, date in (("EVT-08", "4月10日"), ("EVT-07", "4月18日")):
            doc.add_paragraph("ID　" + row, style=style)
            split_value(doc.add_paragraph(), "登録期限　2027年" + date, row[-1])
        doc.save(self.path)
        changed = self.inspect(studio_request(self.path), 1)["findings"][0]["actual"]
        self.assertEqual(changed, {"value": "2027年4月18日", "location": {"kind": "paragraph", "number": 5}})

    def test_hidden_style_inheritance_defaults_and_cycle(self):
        doc = Document()
        doc.add_paragraph("提出資料")
        doc.add_paragraph("番号")
        run_value = doc.add_paragraph().add_run("EVT-07")
        base = doc.styles.add_style("hidden base", WD_STYLE_TYPE.CHARACTER)
        base.font.hidden = True
        derived = doc.styles.add_style("derived", WD_STYLE_TYPE.CHARACTER)
        derived.base_style = base
        # Spare style definitions, e.g. for headings, are not active.
        doc.save(self.path)
        self.assertIsNone(extract_binary("docx", self.path.read_bytes(), "list").error)
        run_value.style = derived
        doc.save(self.path)
        req = publication(self.path, "list", [("番号", "EVT-07")])
        self.assertEqual(self.inspect(req, 3)["unverified"][0]["reason"], "unreliable-text")
        base.font.hidden = False
        base.base_style = derived
        doc.save(self.path)
        self.assertEqual(extract_binary("docx", self.path.read_bytes(), "list").error, "unsupported-style")
        run_value.style = None
        doc.styles["Normal"].font.hidden = True
        doc.save(self.path)
        self.assertEqual(extract_binary("docx", self.path.read_bytes(), "list").error, "unreliable-text")

    def test_fields_revisions_and_dynamic_text_are_unverified(self):
        make_word(self.path, "list", [("番号", "EVT-07")])
        data = self.path.read_bytes()
        for extra in (
            "<w:ins/>", "<w:rPrChange/>", "<w:del/>", "<w:moveTo/>", "<w:fldSimple/>",
            "<w:instrText>value</w:instrText>", "<w:altChunk/>", "<w:br/>", "<w:tab/>",
            "<w:drawing/>", "<w:rPr><w:webHidden/></w:rPr>",
        ):
            with self.subTest(extra=extra):
                modified = replace_part(data, "word/document.xml", lambda xml: xml.replace(
                    b"<w:t>EVT-07", extra.encode() + b"<w:t>EVT-07"
                ))
                result = extract_binary("docx", modified, "list")
                self.assertIn(result.error, {"complex-docx", "unreliable-text"})
                self.assertEqual(result.labels, {})

    def test_additional_cell_value_is_not_ignored(self):
        doc = Document()
        doc.add_paragraph("提出資料")
        label, value = doc.add_table(rows=1, cols=2).rows[0].cells
        label.text = "番号"
        value.text = "EVT-07"
        value.add_paragraph("EVT-08")
        doc.save(self.path)
        req = publication(self.path, "table", [("番号", "EVT-07")])
        self.assertEqual(self.inspect(req, 3)["unverified"][0]["reason"], "complex-table")

    def test_package_targets_and_macros(self):
        make_word(self.path, "list", [("番号", "EVT-07")])
        data = self.path.read_bytes()
        for part, before, after, reason in (
            ("_rels/.rels", b'Target="word/document.xml"', b'Target="word/other.xml"', "invalid-docx"),
            ("word/_rels/document.xml.rels", b'Target="styles.xml"', b'Target="other.xml"', "unsupported-style"),
            ("word/_rels/document.xml.rels", b'Target="theme/theme1.xml"',
             b'TargetMode="External" Target="https://example.invalid/"', "active-content"),
            ("[Content_Types].xml", b"wordprocessingml.document.main+xml", b"word.macroEnabled.main+xml",
             "active-content"),
        ):
            with self.subTest(part=part, reason=reason):
                modified = replace_part(data, part, lambda xml: xml.replace(before, after))
                self.assertEqual(extract_binary("docx", modified, "list").error, reason)
        out = io.BytesIO(data)
        with ZipFile(out, "a") as archive:
            archive.writestr("word/vbaProject.bin", b"test")
        self.assertEqual(extract_binary("docx", out.getvalue(), "list").error, "active-content")
