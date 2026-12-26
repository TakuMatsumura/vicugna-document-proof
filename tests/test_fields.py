"""Exercise field comparisons using the published fixtures, outside the demo."""

import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from docx import Document
from jsonschema import Draft202012Validator

from vicugna_proof import FIELD_VERSION, __version__
from vicugna_proof.contracts import (
    ContractError,
    digest,
    validate_current,
    validate_request,
    validate_result,
)
from vicugna_proof.engine import check
from vicugna_proof.fields import normalize

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "00_input" / "fixtures"
DEMO = ROOT / "00_input" / "reference" / "document-check"


def read(path):
    return json.loads(path.read_bytes())


def inline(doc_id, raw):
    return {
        "documentId": doc_id,
        "format": "markdown",
        "text": raw.decode(),
        "sourceSha256": sha256(raw).hexdigest(),
    }


def file_input(doc_id, path):
    data = path.read_bytes() if path.exists() else b""
    return {
        "documentId": doc_id,
        "format": path.suffix[1:],
        "inputRef": doc_id,
        "sourceSha256": sha256(data).hexdigest(),
    }


def request(inputs, rules):
    return {
        "requestId": "case",
        "contractVersion": FIELD_VERSION,
        "inputs": inputs,
        "rules": rules,
        "inputSetSha256": digest(inputs),
        "rulesSha256": digest(rules),
    }


def rule(doc_id, code, label, kind, expected):
    return {
        "documentId": doc_id,
        "code": code,
        "kind": "field-equals",
        "type": kind,
        "label": label,
        "expected": expected,
    }


def run(req, grants, code):
    cmd = [sys.executable, "-B", "-m", "vicugna_proof", "check", "--stdin"]
    for key, path in grants.items():
        cmd.extend(["--input", f"{key}={path}"])
    proc = subprocess.run(
        cmd, cwd=ROOT, input=json.dumps(req).encode(), capture_output=True, timeout=15, check=False
    )
    res = json.loads(proc.stdout)
    if proc.stderr or proc.returncode != code:
        raise AssertionError((proc.returncode, proc.stderr, res))
    validate_current(req, res, engine_version=__version__, exit_code=code)
    return res


class Fields(unittest.TestCase):
    def test_schema_and_version(self):
        for path in (ROOT / "vicugna_proof" / "schemas").glob("*.fields.schema.json"):
            spec = read(path)
            Draft202012Validator.check_schema(spec)
            self.assertEqual(spec["properties"]["contractVersion"]["const"], FIELD_VERSION)
        req = request([inline("A", b"ID: EV-007")], [rule("A", "code", "ID", "identifier", "EV-007")])
        validate_request(req)
        for v in ("1.0.0", "1.0.1", "1.1.0", []):
            with self.subTest(version=v), self.assertRaises(ContractError):
                validate_request({**req, "contractVersion": v})
        for change in (
            {"referenceId": "A"},
            {"documentId": "unknown"},
            {"expected": " "},
            {"rowKey": {"label": "ID", "value": "X"}},
        ):
            with self.subTest(change=change), self.assertRaises(ContractError):
                validate_request(request(req["inputs"], [{**req["rules"][0], **change}]))

    def test_unreadable_reference_and_duplicate_row_id(self):
        key = {"label": "ID", "value": "A"}
        spec = {
            "documentId": "out",
            "code": "due",
            "kind": "field-equals",
            "type": "date",
            "label": "期限",
            "rowKey": key,
            "referenceId": "source",
        }
        text = "| ID | 期限 |\r\n| --- | --- |\r\n| A | 2027-04-10 |\r\n"
        duplicate = text + "| A | 2027-04-12 |\r\n"
        for source, expected in [("missing", "field-missing"), (duplicate, "multiple-candidates")]:
            req = request([inline("out", text.encode()), inline("source", source.encode())], [spec])
            res = run(req, {}, 3)
            self.assertEqual(res["checkedCount"], 0)
            skipped = res["unverified"][0]
            self.assertEqual((skipped["side"], skipped["reason"]), ("reference", expected))

    def test_typed_values(self):
        for kind, left, right in [
            ("date", "2028年2月29日", "2028/02/29"),
            ("integer-yen", "２万円", "20,000円"),
            ("identifier", "EV-００７", "EV-007"),
        ]:
            with self.subTest(kind=kind):
                self.assertIsNotNone(normalize(kind, left))
                self.assertEqual(normalize(kind, left), normalize(kind, right))
        self.assertNotEqual(normalize("identifier", "EV-007"), normalize("identifier", "EV-7"))
        for kind, value in [
            ("integer-yen", "2,00円"),
            ("integer-yen", "20,000円（税抜）"),
            ("date", "2027/02/29"),
            ("date", "2027-04/08"),
            ("date", "2027-04-08 00:00"),
            ("identifier", "EV-0 07"),
        ]:
            with self.subTest(value=value):
                self.assertIsNone(normalize(kind, value))

    def test_F1_F2_F3(self):
        criteria = read(FIXTURES / "criteria.json")
        rules = [
            rule("event", item["label"], item["label"], item["type"], item["expected"])
            for item in criteria["fieldRules"]
        ]
        for case in read(FIXTURES / "expected.json"):
            if case["stage"] != "P04":
                continue
            with self.subTest(case=case["case"]):
                data = (FIXTURES / case["file"]).read_bytes()
                req = request([inline("event", data)], rules)
                res = run(req, {}, case["expectedExit"])
                for group, key in [
                    ("matches", "equal"),
                    ("findings", "different"),
                    ("unverified", "unchecked"),
                ]:
                    self.assertEqual(len(res[group]), case[key])
                if "difference" in case:
                    actual = res["findings"][0]["actual"]
                    self.assertEqual(actual["location"]["line"], case["difference"]["line"])
                    self.assertEqual(actual["value"], case["difference"]["actual"])
                    loc = actual["location"]
                    self.assertEqual(data[loc["startByte"] : loc["endByte"]], actual["value"].encode())
                if "candidateLines" in case:
                    self.assertEqual(
                        [hit["location"]["line"] for hit in res["unverified"][0]["candidates"]],
                        case["candidateLines"],
                    )

    def test_reject_wrong_result_identity_value_position_and_count(self):
        req = request(
            [inline("draft", b"ID: A\r\nID2: A")], [rule("draft", "code", "ID", "identifier", "A")]
        )
        good = check(req)[0]
        for change in ("code", "value", "line", "count", "missing"):
            res = deepcopy(good)
            item = res["matches"][0]
            if change == "code":
                item["code"] = "other"
            if change == "value":
                item["actual"]["value"] = "B"
            if change == "line":
                item["actual"]["location"].update(line=2, startByte=12, endByte=13)
            if change == "count":
                res["checkedCount"] = 2
            if change == "missing":
                res["matches"] = []
            with self.subTest(change=change), self.assertRaises(ContractError):
                validate_result(req, res)

    def test_partial_unverified_preserves_difference(self):
        doc = inline("draft", "ID：A\n期限：2027-02-29".encode())
        rules = [
            rule("draft", "id", "ID", "identifier", "B"),
            rule("draft", "date", "期限", "date", "2027-03-01"),
        ]
        res = run(request([doc], rules), {}, 3)
        self.assertEqual(res["checkedCount"], 1)
        self.assertEqual(res["unverified"][0]["reason"], "invalid-value")
        self.assertEqual(res["findings"][0]["code"], "id")


@unittest.skipUnless(sys.platform == "linux", "Linux isolation required for binary fixtures")
class BinaryFixtures(unittest.TestCase):
    def test_three_document_regressions(self):
        base = DEMO / "fixtures"
        names = {"提案書": "proposal.md", "見積書": "estimate.docx", "発注書": "order.pdf"}
        config = read(DEMO / "rules.json")
        types = {"id": "identifier", "yen": "integer-yen", "date": "date"}
        cases = [
            ({}, [], []),
            ({"見積書": "edited.docx"}, ["見積書/税込総額"], []),
            ({"発注書": "old-order.pdf"}, ["発注書/納入期限"], []),
            ({"見積書": "pretax.docx"}, [], ["見積書/税込総額"]),
            ({"見積書": "duplicate.docx"}, [], ["見積書/税込総額"]),
            ({"発注書": "scan.pdf"}, [], ["発注書/" + key for key in config["fields"]]),
            ({"発注書": "missing.pdf"}, [], ["発注書/" + key for key in config["fields"]]),
            ({"提案書": "bad-id.md"}, ["提案書/案件ID"], []),
            ({"基準": "revised.json"}, [doc + "/税込総額" for doc in names], []),
            ({"提案書": "draft.md"}, [], []),
        ]
        for number, (changes, differences, skipped) in enumerate(cases, 1):
            with self.subTest(case=number):
                expected = read(base / changes.get("基準", "approved.json"))
                inputs, rules, grants = [], [], {}
                for doc, name in names.items():
                    path = base / changes.get(doc, name)
                    if path.suffix == ".md":
                        inputs.append(inline(doc, path.read_bytes()))
                    else:
                        grants[doc] = path
                        inputs.append(file_input(doc, path))
                    for field, kind in config["fields"].items():
                        rules.append(
                            rule(
                                doc,
                                doc + "/" + field,
                                config["labels"][doc][field],
                                types[kind],
                                expected[field],
                            )
                        )
                res = run(request(inputs, rules), grants, 3 if skipped else 1 if differences else 0)
                self.assertEqual(len(res["matches"]), 9 - len(skipped) - len(differences))
                self.assertEqual([i["code"] for i in res["findings"]], differences)
                self.assertEqual([i["code"] for i in res["unverified"]], skipped)
                if number == 2:
                    self.assertEqual(
                        res["findings"][0]["actual"],
                        {"value": "3,000,000円", "location": {"kind": "paragraph", "number": 5}},
                    )
                if number == 3:
                    self.assertEqual(
                        res["findings"][0]["actual"]["location"],
                        {"kind": "page", "number": 1, "line": 6},
                    )
                if number == 5:
                    self.assertEqual(len(res["unverified"][0]["candidates"]), 2)
                if number == 7:
                    self.assertFalse(grants["発注書"].exists())
                if number == 10:
                    # Literal and field contracts are separately versioned.
                    marker = {
                        "kind": "missing-marker",
                        "code": "marker",
                        "literal": config["markers"][0],
                    }
                    req = {**request([inputs[0]], [marker]), "contractVersion": "1.0.0"}
                    self.assertEqual(len(run(req, {}, 1)["findings"]), 1)

    def test_word_name_value_pair(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "pair.docx"
            doc = Document()
            table = doc.add_table(rows=1, cols=2)
            table.cell(0, 0).text = "税込代金"
            table.cell(0, 1).text = "３万円"
            doc.save(path)
            req = request(
                [file_input("out", path)],
                [rule("out", "amount", "税込代金", "integer-yen", "30,000円")],
            )
            measured = run(req, {"out": path}, 0)["matches"][0]
            self.assertEqual(
                measured["actual"]["location"], {"kind": "cell", "table": 1, "row": 1, "column": 2}
            )

    def test_word_table_order_ambiguity_and_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "table.docx"
            rules = [rule("out", "date", "期限", "date", "2027-04-12")]
            for order in (["2027年4月12日", "2027年4月10日"], ["2027年4月10日", "2027年4月12日"]):
                document = Document()
                table = document.add_table(rows=3, cols=2)
                table.cell(0, 0).text = "ID"
                table.cell(0, 1).text = "期限"
                for index, value in enumerate(order, 1):
                    table.cell(index, 0).text = "A" if "12日" in value else "B"
                    table.cell(index, 1).text = value
                document.save(path)
                inputs = [file_input("out", path)]
                grants = {"out": path}
                self.assertEqual(
                    run(request(inputs, rules), grants, 3)["unverified"][0]["reason"],
                    "multiple-candidates",
                )
                keyed = [{**rules[0], "rowKey": {"label": "ID", "value": "A"}}]
                req = request(inputs, keyed)
                original = path.read_bytes()
                res = run(req, grants, 0)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(
                    res["matches"][0]["actual"]["location"],
                    {"kind": "cell", "table": 1, "row": order.index("2027年4月12日") + 2, "column": 2},
                )
            table.cell(1, 1).merge(table.cell(2, 1))
            document.save(path)
            self.assertEqual(run(req, grants, 3)["unverified"][0]["reason"], "source-changed")
            changed = request([file_input("out", path)], keyed)
            self.assertEqual(run(changed, grants, 3)["unverified"][0]["reason"], "merged-cell")
            with self.assertRaises(ContractError):
                validate_result(changed, res)
