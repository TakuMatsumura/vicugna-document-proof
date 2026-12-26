"""Exact text must be supported by an unbroken, visibly numbered page sequence."""
import unittest
from copy import deepcopy
from pathlib import Path

from vicugna_proof._reader import _join_pdf_parts, Unsupported
from vicugna_proof.contracts import ContractError, validate_current
from vicugna_proof import __version__
from tests.test_publication import publication


def piece(number, index, label="項目", count=3):
    return [label, f"{index}　", {"kind": "page", "number": number, "line": 3}, (index, count)]


class Continuation(unittest.TestCase):
    def test_single_field_spans_only_its_own_pages(self):
        standalone = ["項目", "4", {"kind": "page", "number": 5, "line": 3}]
        parts = [piece(2, 1), piece(3, 2), piece(4, 3), standalone]
        self.assertEqual(_join_pdf_parts(parts), [
            ["項目", "1　2　3　", {"kind": "page", "number": 2, "endPage": 4, "line": 3}],
            standalone,
        ])
        self.assertNotIn("endPage", parts[0][2])

    def test_never_cross_a_gap_duplicate_or_changed_heading(self):
        first, second, third = piece(1, 1), piece(2, 2), piece(3, 3)
        for invalid in (
            [first], [second, third], [first, third, second], [first, first, third],
            [first, piece(2, 2, "別欄"), third], [first, piece(2, 2, count=4), third],
            [first, piece(3, 2), piece(4, 3)], [first, second[:3], third],
        ):
            with self.subTest(pages=invalid), self.assertRaisesRegex(Unsupported, "broken-continuation"):
                _join_pdf_parts(invalid)

    def test_reject_unsound_end_page(self):
        req = publication(Path("absent.pdf"), "table", [("本文", "AB")])
        current = {k: v for k, v in req.items() if k not in ("inputs", "rules")}
        loc = {"kind": "page", "number": 2, "endPage": 3, "line": 3}
        hit = {"code": "0", "documentId": "out", "actual": {"value": "AB", "location": loc}}
        current.update(engineVersion=__version__, status="clean", checkedCount=1,
                       matches=[hit], findings=[], unverified=[])
        validate_current(req, current, engine_version=__version__, exit_code=0)
        for override in ({"endPage": 1}, {"endPage": 2}, {"endPage": 65}, {"line": 4}):
            bad = deepcopy(current)
            bad["matches"][0]["actual"]["location"].update(override)
            with self.assertRaises(ContractError):
                validate_current(req, bad, engine_version=__version__, exit_code=0)
