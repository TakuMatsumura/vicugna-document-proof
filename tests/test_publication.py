"""P04/P05: independent DOCX and PDF checks against the export snapshot."""

import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from docx import Document
from docx.shared import RGBColor
from jsonschema import Draft202012Validator
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject, RectangleObject

from tests.test_fields import DEMO, ROOT, file_input, inline, read, request, rule, run
from vicugna_proof import FIELD_VERSION, PUBLICATION_VERSION, __version__
from vicugna_proof.contracts import ContractError, validate_current, validate_request
from vicugna_proof.engine import check


def publication(path, layout, entries):
    rules = [
        dict(rule("out", str(i), label, "exact-text", value), layout=layout)
        for i, (label, value) in enumerate(entries)
    ]
    return dict(request([file_input("out", path)], rules), contractVersion=PUBLICATION_VERSION)


def make_word(path, layout, entries, hide=False):
    document = Document()
    document.add_paragraph("提出資料")
    if layout == "table":
        table = document.add_table(rows=0, cols=2)
    for label, value in entries:
        if layout == "list":
            document.add_paragraph(label)
            run = document.add_paragraph().add_run(value)
        else:
            first, second = table.add_row().cells
            first.text = label
            run = second.paragraphs[0].add_run(value)
        if hide:
            run.font.color.rgb = RGBColor(255, 255, 255)
    document.save(path)


def make_pdf(path, layout, change=""):
    """Reuse the existing synthetic order's embedded glyphs, with a new text stream."""
    writer = PdfWriter()
    page = writer.add_page(PdfReader(DEMO / "fixtures" / "order.pdf").pages[0])
    x, y = (185, 485) if layout == "table" else (60, 465)

    def line(font, size, x, y, codes):
        return (
            f"q BT 0 0 0 rg /{font} {size} Tf 24 TL 1 0 0 1 {x} {y} Tm "
            f"<{codes}> Tj T* ET Q\n"
        )

    content = line("F2", 18, 45, 525, "010203")   # 発注書
    content += line("F4", 10, 45, 485, "01020304")  # 案件ID
    content += line("F4", 11, x, y, "060708")  # R-0
    content += line("F4", 11, x, y - 18, "0908" if change == "edit" else "090A")  # 40 / 42
    if change == "crop":
        page[NameObject("/CropBox")] = RectangleObject([0, 0, 419, 400])
    if change == "overlap":
        content += line("F4", 11, x, y, "090A")
    if change == "stroke":
        content += f"q 0 0 0 RG 2 w [] 0 d 45 {y} m 45 {y} m 350 {y} l S Q\n"
    stream = DecodedStreamObject()
    stream.set_data(content.encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)


class PublicationContract(unittest.TestCase):
    def test_publication_schema_versions(self):
        for kind in ("CheckRequest", "CheckResult"):
            spec = read(ROOT / "vicugna_proof" / "schemas" / f"{kind}.publication.schema.json")
            Draft202012Validator.check_schema(spec)
            self.assertEqual(spec["properties"]["contractVersion"]["const"], PUBLICATION_VERSION)
        req = publication(Path("absent.docx"), "table", [("ID", "B")])
        validate_request(req)
        with self.assertRaises(ContractError):
            validate_request(dict(req, contractVersion=FIELD_VERSION))
        for changes in (
            {"type": "date"}, {"layout": "auto"}, {"expected": "X" * 4097},
            {"label": " "}, {"rowKey": {"label": "ID", "value": "A"}},
            {"expected": "first\nsecond"}, {"referenceId": "A"},
        ):
            rules = [{**req["rules"][0], **changes}]
            with self.subTest(changes=changes), self.assertRaises(ContractError):
                validate_request(dict(request(req["inputs"], rules), contractVersion=PUBLICATION_VERSION))

    def test_invalid_selector_never_opens_file(self):
        for key, layout in (("ID", "list"), ("name", "table")):
            req = publication(Path("absent.docx"), "list", [("ID", "A"), (key, "B")])
            req["rules"][1]["layout"] = layout
            req = dict(request(req["inputs"], req["rules"]), contractVersion=PUBLICATION_VERSION)
            with self.subTest(key=key), patch("vicugna_proof.sources._read_file") as read_file:
                res, code = check(req, grants={"out": "absent.docx"})
                self.assertEqual((code, res["error"]), (2, "invalid-selector"))
                read_file.assert_not_called()

    def test_markdown_irregular_row_must_not_conceal_duplicate(self):
        text = "| ID | 期限 |\r\n| --- | --- |\r\n| A | 2027/4/8 |\r\n"
        spec = dict(rule("md", "date", "期限", "date", "2027-04-08"),
                    rowKey={"label": "ID", "value": "A"})
        for end in ("| A | 2027/4/9", "| A | X\\|Y |"):
            current = request([inline("md", (text + end).encode())], [spec])
            res = run(current, {}, 3)
            self.assertEqual(res["unverified"][0]["reason"], "irregular-table")


@unittest.skipUnless(sys.platform == "linux", "isolated document inspection requires Linux")
class PublicationFiles(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)

    def test_docx_wraparound_full_width_spaces_and_position(self):
        path = self.directory / "output.docx"
        entries = [("機能要件 1", " 予約を１回変更できる。 "), ("機能要件 2", "文" * 4096)]
        for layout in ("list", "table"):
            with self.subTest(layout=layout):
                make_word(path, layout, entries)
                req = publication(path, layout, entries)
                original = path.read_bytes()
                res = run(req, {"out": path}, 0)
                self.assertEqual(res["checkedCount"], 2)
                self.assertEqual(res["matches"][0]["actual"]["value"], entries[0][1])
                self.assertEqual(path.read_bytes(), original)
                bad = deepcopy(res)
                bad["matches"][0]["actual"]["location"] = {"kind": "paragraph", "number": 2}
                with self.assertRaises(ContractError):
                    validate_current(req, bad, engine_version=__version__, exit_code=0)
                make_word(path, layout, [entries[1], ("機能要件 1", "予約を1回変更できる。")])
                self.assertEqual(run(req, {"out": path}, 3)["unverified"][0]["reason"], "source-changed")
                updated = publication(path, layout, entries)
                finding = run(updated, {"out": path}, 1)["findings"][0]
                self.assertEqual(finding["code"], "0")
                position = ({"kind": "paragraph", "number": 5} if layout == "list"
                            else {"kind": "cell", "table": 1, "row": 2, "column": 2})
                self.assertEqual(finding["actual"]["location"], position)

    def test_unknown_duplicate_and_hidden_docx(self):
        path = self.directory / "output.docx"
        original = [("項目", "同一")]
        for duplicate, hidden, layout, reason in (
            (True, False, "table", "multiple-candidates"),
            (False, False, "list", "layout-mismatch"),
            (False, True, "table", "unreliable-text"),
        ):
            with self.subTest(reason=reason):
                make_word(path, "table", original * (2 if duplicate else 1), hidden)
                result = run(publication(path, layout, original), {"out": path}, 3)
                self.assertEqual(result["matches"], [])
                self.assertEqual(result["unverified"][0]["reason"], reason)
                self.assertEqual(len(result["unverified"][0]["candidates"]), 2 if duplicate else 0)

    def test_wrapped_pdf_and_replaced_output(self):
        path = self.directory / "output.pdf"
        for layout in ("list", "table"):
            with self.subTest(layout=layout):
                make_pdf(path, layout)
                original = path.read_bytes()
                entries = [("案件ID", "R-042")]
                req = publication(path, layout, entries)
                accepted = run(req, {"out": path}, 0)
                actual = accepted["matches"][0]["actual"]
                self.assertEqual(actual["location"], {"kind": "page", "number": 1, "line": 3})
                self.assertEqual(actual["value"], "R-042")
                self.assertEqual(path.read_bytes(), original)
                make_pdf(path, layout, "edit")
                self.assertEqual(run(req, {"out": path}, 3)["unverified"][0]["reason"], "source-changed")
                changed = publication(path, layout, entries)
                with self.assertRaises(ContractError):
                    validate_current(changed, accepted, engine_version=__version__, exit_code=0)
                res = run(changed, {"out": path}, 1)
                self.assertEqual(res["findings"][0]["actual"]["value"], "R-040")

    def test_pdf_ambiguous_visibility_and_wrong_layout(self):
        path = self.directory / "output.pdf"
        for change in ("crop", "stroke", "overlap", "layout"):
            with self.subTest(change=change):
                make_pdf(path, "list", change)
                layout = "table" if change == "layout" else "list"
                req = publication(path, layout, [("案件ID", "R-042")])
                result = run(req, {"out": path}, 3)
                self.assertEqual(result["matches"], [])
                self.assertEqual(result["checkedCount"], 0)
                self.assertIn(result["unverified"][0]["reason"],
                              ("unreliable-text", "layout-mismatch", "visual-content"))
