"""Synthetic Studio A4 pages with wrapped cells and records crossing pages."""

import io
import sys
import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from tests.test_fields import DEMO, file_input, request, rule, run
from vicugna_proof._reader import Unsupported, _print_grid, _print_parts, pdf


def draw(x, y, text):
    # Character order of the embedded subset /F4 in the synthetic order form.
    alphabet = "案件ID：R-042納期207/31"
    codes = bytes(alphabet.index(c) + 1 for c in text).hex()
    return f"BT /F4 14 Tf 1 0 0 -1 {x} {y} Tm <{codes}> Tj ET "


def table(key, page=1):
    # Continue the original print coordinates across page boundaries.
    offset = (page - 1) * 360
    data = f"0.75 0 0 -0.75 0 300 cm q 0 0 350 360 re W* n q 1 0 0 1 0 {-offset} cm 0 0 0 rg "
    for top, height in ((11, 39), (51, 69), (121, 39)):
        for x in (0, 100, 210, 340):
            data += f"{x} {offset + top} 1 {height} re f "
    for y in (10, 50, 120, 160):
        for x, width in ((0, 101), (101, 110), (211, 130)):
            data += f"{x} {offset + y} {width} 1 re f "

    def cell(x, y, value):
        return draw(x, offset + y, value)

    # Skia paints the second line of the middle cell before the third cell.
    data += cell(8, 35, "ID") + cell(108, 35, "案件") + cell(218, 35, "納期")
    data += cell(8, 75, key) + cell(108, 75, "案件") + cell(108, 100, "042")
    data += cell(218, 75, "2027/04/") + cell(218, 100, "12")
    data += cell(8, 145, key + "0") + cell(108, 145, "案件") + cell(218, 145, "2027/04/14")
    return data + "Q Q"


def printed(*pages):
    source = PdfReader(DEMO / "fixtures" / "order.pdf").pages[0]
    writer = PdfWriter()
    writer.add_metadata({"/Producer": "Skia/PDF test"})
    for data in pages:
        page = writer.add_page(source)
        stream = DecodedStreamObject()
        stream.set_data(data.encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class PrintedTable(unittest.TestCase):
    def test_multiple_wrapped_columns_and_physical_lines(self):
        rows = pdf(printed(table("R-041"), table("R-042", 2)))["records"]
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[2]["案件"][0], "案件042")
        self.assertEqual(rows[2]["納期"], ["2027/04/12", {"kind": "page", "number": 2, "line": 2}])
        self.assertEqual(rows[3]["ID"], ["R-0420", {"kind": "page", "number": 2, "line": 4}])

    @unittest.skipUnless(sys.platform == "linux", "requires isolated file reader")
    def test_isolated_cli_uses_second_page_id(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "table.pdf"
            path.write_bytes(printed(table("R-041"), table("R-042", 2)))
            spec = rule("out", "due", "納期", "date", "2027-04-12")
            spec["rowKey"] = {"label": "ID", "value": "R-042"}
            result = run(request([file_input("out", path)], [spec]), {"out": path}, 0)
            location = result["matches"][0]["actual"]["location"]
            self.assertEqual(location, {"kind": "page", "number": 2, "line": 2})

    def test_missing_or_different_continuation_header(self):
        second = table("R-042", 2)
        for before, after in (
            (draw(8, 395, "ID"), draw(8, 395, "R-0")),
            (draw(108, 395, "案件"), draw(108, 395, "件")),
            (draw(218, 395, "納期"), draw(218, 395, "案件")),
        ):
            with self.subTest(after=after), self.assertRaises(Unsupported):
                pdf(printed(table("R-041"), second.replace(before, after)))

    def test_removed_reordered_or_repeated_pages(self):
        first, second, third = table("R-041"), table("R-042", 2), table("R-043", 3)
        self.assertEqual(len(pdf(printed(first, second, third))["records"]), 6)
        for pages in ((first, third), (second, third), (first, third, second), (first, first)):
            with self.subTest(count=len(pages)), self.assertRaisesRegex(Unsupported, "layout-mismatch"):
                pdf(printed(*pages))

    def test_broken_grid_and_ambiguous_wrapping(self):
        for before, after in (
            ("100 51 1 69 re f ", ""),
            ("101 120 110 1 re f ", ""),
            (draw(8, 75, "R-041"), ""),
            (draw(108, 100, "042"), draw(118, 100, "042")),
            (draw(108, 100, "042"), draw(108, 100, "案件" * 5)),
            (draw(108, 100, "042"), draw(108, 82, "042")),
            (draw(108, 100, "042"), draw(108, 75, "042")),
        ):
            with self.subTest(before=before, after=after), self.assertRaises(Unsupported):
                pdf(printed(table("R-041").replace(before, after)))


class PrintedList(unittest.TestCase):
    title = (1, 30, {8: "ID　EVT-01"}, 16.4)
    date = (2, 56, {8: "登録期限　2027年4月12日"}, 14.5)
    second = (3, 88, {8: "ID　EVT-02"}, 16.4)
    continued = (1, 30, {8: "登録期限　2027年4月18日"}, 14.5)

    def test_split_at_field_boundary(self):
        pages = [[self.title, self.date, self.second], [self.continued]]
        row = _print_parts(pages)["records"][1]
        self.assertEqual(row["ID"][1], {"kind": "page", "number": 1, "line": 3})
        self.assertEqual(row["登録期限"], ["2027年4月18日", {"kind": "page", "number": 2, "line": 1}])

    def test_unconfirmed_or_changed_field_sequence(self):
        extra = (4, 110, {8: "会場　北館"}, 14.5)
        for page in ([self.title], [self.title, self.date, self.second, extra]):
            with self.subTest(page=page), self.assertRaises(Unsupported):
                _print_parts([page, [self.continued]])

    def test_soft_wrap_requires_same_marked_block_and_right_margin(self):
        for block, end, wraps in ((5, 325, True), (6, 325, False), (5, 200, False)):
            with self.subTest(block=block, end=end):
                rows = {30: ({8: "会場　北館"}, 14.5), 56: ({8: "三階"}, 14.5)}
                groups = {30: {5}, 56: {block}}
                result = _print_grid(rows, {(30, 8): end}, {}, {}, groups, 330)
                self.assertEqual(len(result), 1 if wraps else 2)
                self.assertEqual(result[0][2][8], "会場　北館三階" if wraps else "会場　北館")
