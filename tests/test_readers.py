"""P05: use synthetic files and probe actual OS restrictions in a child process."""

import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from tests.test_fields import DEMO, file_input, request, rule, run
from vicugna_proof import _reader, sources
from vicugna_proof.contracts import ContractError, validate_current
from vicugna_proof.engine import check


@unittest.skipUnless(sys.platform == "linux", "binary isolation requires Linux")
class ReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.order = DEMO / "fixtures" / "order.pdf"
        self.rules = [rule("target", "time", "納期", "date", "2027-03-31")]

    def snapshot(self, path):
        return request([file_input("target", path)], self.rules)

    def test_pdf_mixed_and_invisible_text(self):
        for change in ("mixed", "invisible", "actual-text", "white"):
            with self.subTest(change=change):
                writer = PdfWriter()
                page = writer.add_page(PdfReader(self.order).pages[0])
                if change == "mixed":
                    page.merge_page(PdfReader(self.order.with_name("scan.pdf")).pages[0])
                else:
                    content = page.get_contents().get_data()
                    if change == "invisible":
                        content = content.replace(b"BT", b"BT 3 Tr")
                    elif change == "actual-text":
                        content = content.replace(b"/MCID 0", b"/MCID 0 /ActualText (other)")
                    else:
                        content = content.replace(b"BT", b"1 1 1 rg BT")
                    stream = DecodedStreamObject()
                    stream.set_data(content)
                    page[NameObject("/Contents")] = writer._add_object(stream)
                path = self.tmp / "order.pdf"
                writer.write(path)
                self.assertIn("2027/03/31", PdfReader(path).pages[0].extract_text())
                res = run(self.snapshot(path), {"target": path}, 3)
                self.assertEqual(res["matches"], [])
                self.assertIn(res["unverified"][0]["reason"], ("unreliable-text", "visual-content"))

    def test_pdf_replaced_after_check(self):
        path = self.tmp / "out.pdf"
        path.write_bytes(self.order.read_bytes())
        req = self.snapshot(path)
        accepted = run(req, {"target": path}, 0)
        path.write_bytes(self.order.with_name("old-order.pdf").read_bytes())
        current = self.snapshot(path)
        with self.assertRaises(ContractError):
            validate_current(current, accepted, engine_version=accepted["engineVersion"], exit_code=0)
        self.assertEqual(run(req, {"target": path}, 3)["unverified"][0]["reason"], "source-changed")
        changed = run(current, {"target": path}, 1)
        self.assertEqual(changed["findings"][0]["actual"]["value"], "2027/03/15")
        self.assertNotEqual(accepted["inputSetSha256"], changed["inputSetSha256"])

    def test_no_grant_and_symlinks(self):
        req = self.snapshot(self.order)
        req["inputs"][0]["inputRef"] = str(self.order)
        req = request(req["inputs"], self.rules)
        self.assertEqual(run(req, {}, 3)["unverified"][0]["reason"], "reader-unavailable")
        link = self.tmp / "alias"
        link.symlink_to(self.order)
        linked_dir = self.tmp / "linked"
        linked_dir.symlink_to(self.order.parent, target_is_directory=True)
        for path in (link, linked_dir / self.order.name):
            with self.subTest(path=path):
                result = run(req, {str(self.order): path}, 3)
                self.assertEqual(result["unverified"][0]["reason"], "input-unavailable")

    def test_invalid_request_never_opens_grant(self):
        req = self.snapshot(self.order)
        req["rulesSha256"] = "0" * 64
        with patch.object(sources, "_read_file") as read:
            result, code = check(req, grants={"target": self.order})
        read.assert_not_called()
        self.assertEqual((code, result["status"]), (2, "failed"))

    def test_file_and_archive_limits(self):
        path = self.tmp / "big.docx"
        with path.open("wb") as f:
            f.truncate(sources.MAX_FILE + 1)
        self.assertEqual(
            run(self.snapshot(path), {"target": path}, 3)["unverified"][0]["reason"], "file-limit"
        )
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("word/document.xml", b" " * (_reader.MAX_EXPANDED + 1))
        self.assertEqual(
            run(self.snapshot(path), {"target": path}, 3)["unverified"][0]["reason"], "archive-limit"
        )

    def test_bad_documents_and_timeout(self):
        for fmt in ("pdf", "docx"):
            path = self.tmp / ("broken." + fmt)
            path.write_bytes(b"broken document")
            result = run(self.snapshot(path), {"target": path}, 3)
            self.assertEqual(result["unverified"][0]["reason"], "invalid-document")
            self.assertEqual(path.read_bytes(), b"broken document")
        with patch.object(sources, "READER_TIMEOUT", 0.001):
            result, code = check(self.snapshot(self.order), grants={"target": self.order})
        self.assertEqual((code, result["unverified"][0]["reason"]), (3, "reader-timeout"))

    def test_worker_cannot_open_files_or_create_sockets(self):
        source = self.tmp / "synthetic.txt"
        source.write_text("unchanged")
        probe = """
import runpy, socket, sys
worker = runpy.run_path(sys.argv[1])
worker["restrict"]()
for action in (lambda: open(sys.argv[2], "rb"), lambda: open(sys.argv[2], "wb"), socket.socket):
    try:
        action()
    except PermissionError:
        continue
    raise AssertionError("expected EPERM")
"""
        subprocess.run(
            [sys.executable, "-I", "-B", "-c", probe, _reader.__file__, source], check=True, timeout=5
        )
        self.assertEqual(source.read_text(), "unchanged")
