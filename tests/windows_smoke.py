"""Offline CLI smoke test. Use only the installed package and synthetic files."""

import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from hashlib import sha256
from pathlib import Path

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from vicugna_proof import FIELD_VERSION, __version__
from vicugna_proof.contracts import digest, validate_current


def word_fixture():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as doc:
        doc.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
        doc.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="word/document.xml" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/officeDocument"/></Relationships>',
        )
        doc.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>ID：EV-007</w:t></w:r></w:p></w:body></w:document>',
        )
    return buf.getvalue()


def pdf_fixture():
    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 700 Td (ID: EV-007) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def check(path, original, expected, code, reason=None):
    inputs = [{
        "documentId": "sample",
        "format": path.suffix[1:],
        "inputRef": "grant",
        "sourceSha256": sha256(original).hexdigest(),
    }]
    rules = [{
        "documentId": "sample",
        "kind": "field-equals",
        "type": "identifier",
        "label": "ID",
        "code": "identifier",
        "expected": expected,
    }]
    request = {
        "requestId": "windows-smoke",
        "contractVersion": FIELD_VERSION,
        "inputs": inputs,
        "inputSetSha256": digest(inputs),
        "rules": rules,
        "rulesSha256": digest(rules),
    }
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-m", "vicugna_proof", "check", "--stdin",
         "--input", f"grant={path}"],
        input=json.dumps(request).encode(),
        capture_output=True,
        timeout=30,
        env={"SystemRoot": os.environ["SystemRoot"]} if sys.platform == "win32" else {},
    )
    result = json.loads(proc.stdout)
    validate_current(request, result, engine_version=__version__, exit_code=proc.returncode)
    if (
        proc.stderr
        or proc.returncode != code
        or (reason and result["unverified"][0]["reason"] != reason)
    ):
        raise AssertionError((path.suffix, code, reason, proc.returncode, result))


def main():
    with tempfile.TemporaryDirectory() as folder:
        for fmt, data in (("docx", word_fixture()), ("pdf", pdf_fixture())):
            path = Path(folder).resolve() / ("照合 サンプル." + fmt)
            path.write_bytes(data)
            check(path, data, "EV-007", 0)
            check(path, data, "EV-008", 1)
            if path.read_bytes() != data:
                raise AssertionError("source modified")
            path.write_bytes(b"invalid")
            check(path, data, "EV-007", 3, "source-changed")
            check(path, b"invalid", "EV-007", 3, "invalid-document")
            print(f"{fmt}: match, mismatch, changed source and invalid input passed")


if __name__ == "__main__":
    main()
