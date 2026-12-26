"""Run the installed Proof CLI against an actual Studio checkout's 1.0.0 fixtures.

This host runs only the reviewed Studio input checker in a temporary directory.
The test host creates a synthetic Word file for the separate field protocol.
No Studio GUI or Microsoft Word installation is used.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from docx import Document
from jsonschema import Draft202012Validator

from vicugna_proof import FIELD_VERSION, __version__
from vicugna_proof.contracts import ContractError, validate_current, validate_result
from vicugna_proof.engine import check

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT / "00_input" / "contracts"
# Audited check_inputs.py in Studio 73a348a. Do not execute an arbitrary checkout.
CHECKER_SHA256 = "a5f12c2435f7faf7328d78e925d2edb9e74f9e2c3575aa71699bd246fef82291"
CASES = {"clean": 0, "findings": 1, "failed": 2, "unavailable": 3, "unverified": 3}


def read(path):
    return json.loads(path.read_bytes())


def encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def schema(folder, name):
    spec = read(folder / f"{name}.schema.json")
    Draft202012Validator.check_schema(spec)
    return Draft202012Validator(spec)


def examples(folder):
    for name in ("DocumentView", "EditIntent"):
        yield name, read(folder / "examples" / f"{name}.json")
    for case in CASES:
        for kind in ("Request", "Result"):
            yield "Check" + kind, read(folder / "examples" / f"{case}.{kind.lower()}.json")


def workshop_request(text, literal):
    inputs = [
        {
            "documentId": "workshop",
            "format": "markdown",
            "text": text,
            "sourceSha256": sha256(text.encode()).hexdigest(),
        }
    ]
    rules = [{"kind": "forbidden-literal", "code": "DATE", "literal": literal}]
    return {
        "contractVersion": "1.0.0",
        "requestId": "same-id-for-freshness-test",
        "inputs": inputs,
        "rules": rules,
        "inputSetSha256": sha256(encode(inputs)).hexdigest(),
        "rulesSha256": sha256(encode(rules)).hexdigest(),
    }


def invoke(command, payload):
    return subprocess.run(
        [command, "check", "--stdin"], input=payload, capture_output=True, timeout=10, check=False
    )


def offline(_):
    raise OSError("synthetic engine failure")


class StudioContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contracts = studio / "00_input" / "contracts"
        cls.samples = cls.contracts / "examples"
        cls.request = schema(cls.contracts, "CheckRequest")
        cls.result = schema(cls.contracts, "CheckResult")

    def run_proof(self, req, code, *, raw=None):
        self.request.validate(req)
        process = invoke(proof, raw if raw is not None else encode(req))
        self.assertEqual(process.returncode, code, process.stderr)
        self.assertEqual(process.stderr, b"")
        result = json.loads(process.stdout.decode())
        self.result.validate(result)
        validate_current(req, result, engine_version=__version__, exit_code=process.returncode)
        return result

    def test_shared_contract_tree(self):
        def snapshot(folder):
            return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

        self.assertEqual(snapshot(self.contracts), snapshot(PROOF))

    def test_both_directions(self):
        for provider, consumer in ((PROOF, self.contracts), (self.contracts, PROOF)):
            validators = {
                name: schema(consumer, name)
                for name in ("DocumentView", "EditIntent", "CheckRequest", "CheckResult")
            }
            for kind, obj in examples(provider):
                validator = validators[kind]
                validator.validate(obj)
                self.assertFalse(validator.is_valid({**obj, "contractVersion": "99.0.0"}))

    def test_studio_examples_through_cli(self):
        for name, code in CASES.items():
            if name == "unavailable":
                continue  # A normal request must not switch off the engine based on its ID.
            with self.subTest(case=name):
                raw = (self.samples / f"{name}.request.json").read_bytes()
                expected = read(self.samples / f"{name}.result.json")
                result = self.run_proof(json.loads(raw), code, raw=raw)
                self.assertEqual(result, {**expected, "engineVersion": __version__})

    def test_engine_unavailable_with_injected_fault(self):
        req = read(self.samples / "unavailable.request.json")
        expected = read(self.samples / "unavailable.result.json")
        self.assertEqual(validate_result(req, expected), 3)
        result, code = check(req, engine=offline)
        self.result.validate(result)
        self.assertEqual(code, 3)
        self.assertEqual(result, {**expected, "engineVersion": __version__})
        # The same valid request on a running engine must actually be inspected.
        self.assertEqual(self.run_proof(req, 1)["status"], "findings")

    def test_studio_checker_receives_real_results(self):
        # Keep the checked-in expectations untouched. Build a separate receiver
        # directory with only generated results and the original Studio requests.
        with tempfile.TemporaryDirectory() as folder:
            receiver = Path(folder) / "receiver"
            shutil.copytree(
                studio / "00_input",
                receiver,
                ignore=shutil.ignore_patterns("*.result.json", "__pycache__"),
            )
            checker = receiver / "check_inputs.py"
            self.assertEqual(sha256(checker.read_bytes()).hexdigest(), CHECKER_SHA256)
            target = receiver / "contracts" / "examples"
            for name, code in CASES.items():
                raw = (self.samples / f"{name}.request.json").read_bytes()
                req = json.loads(raw)
                if name == "unavailable":
                    result, actual = check(req, engine=offline)
                    self.assertEqual(actual, code)
                else:
                    result = self.run_proof(req, code, raw=raw)
                (target / f"{name}.result.json").write_bytes(encode(result))

            def receive():
                return subprocess.run(
                    [sys.executable, "-I", "-B", checker, "--schema"],
                    cwd=receiver,
                    capture_output=True,
                    timeout=10,
                    check=False,
                )

            accepted = receive()
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            self.assertIn(b"7 tasks, 1 edit, 5 check scenarios", accepted.stdout)
            # Negative control: a valid result with a foreign request ID.
            path = target / "clean.result.json"
            path.write_bytes(encode({**read(path), "requestId": "other"}))
            rejected = receive()
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn(b"ValueError: clean", rejected.stderr)

    def test_missing_executable_has_no_valid_result(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(FileNotFoundError):
            invoke(Path(folder) / "absent", (self.samples / "unavailable.request.json").read_bytes())

    def test_reject_ambiguous_binary_inputs(self):
        for fmt in ("docx", "pdf"):
            with self.subTest(format=fmt):
                req = read(self.samples / "unverified.request.json")
                req["inputs"][1].update(format=fmt, text="ambiguous")
                req["inputSetSha256"] = sha256(encode(req["inputs"])).hexdigest()
                self.assertEqual(self.run_proof(req, 2)["error"], "ambiguous-input")

    @unittest.skipUnless(sys.platform == "linux", "Word reader requires Linux isolation")
    def test_workshop_word_edit_and_stale_result(self):
        fixture_path = studio / "00_input" / "fixtures" / "workshop.json"
        original = fixture_path.read_bytes()
        sample = json.loads(original)
        source = sample["expected"]["after"]
        table_rows = [
            [cell.strip() for cell in line[1:-1].split("|")]
            for line in source.splitlines()
            if line.startswith("|")
        ]
        header, _, *rows = table_rows
        rules = [
            {
                "kind": "field-equals",
                "code": row[0],
                "documentId": "output",
                "label": "登録期限",
                "type": "date",
                "referenceId": "source",
                "rowKey": {"label": "ID", "value": row[0]},
            }
            for row in rows
        ]

        def snapshot():
            inputs = [
                {
                    "documentId": "source",
                    "format": "markdown",
                    "text": source,
                    "sourceSha256": sha256(source.encode()).hexdigest(),
                },
                {
                    "documentId": "output",
                    "format": "docx",
                    "inputRef": "word",
                    "sourceSha256": sha256(path.read_bytes()).hexdigest(),
                },
            ]
            return {
                "contractVersion": FIELD_VERSION,
                "requestId": "same-request",
                "inputs": inputs,
                "inputSetSha256": sha256(encode(inputs)).hexdigest(),
                "rules": rules,
                "rulesSha256": sha256(encode(rules)).hexdigest(),
            }

        def inspect(req, code):
            before = path.read_bytes()
            proc = subprocess.run(
                [proof, "check", "--stdin", "--input", f"word={path}"],
                input=encode(req),
                capture_output=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, code, proc.stderr)
            self.assertEqual(proc.stderr, b"")
            result = json.loads(proc.stdout)
            validate_current(req, result, engine_version=__version__, exit_code=code)
            self.assertEqual(path.read_bytes(), before)
            return result

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workshop.docx"
            document = Document()
            table = document.add_table(rows=0, cols=len(header))
            for row in [header, *rows]:
                for cell, text in zip(table.add_row().cells, row):
                    cell.text = text
            document.save(path)
            previous = snapshot()
            first = inspect(previous, 0)
            self.assertEqual(len(first["matches"]), 2)
            edited = Document(path)
            edited.tables[0].cell(1, 2).text = "2027年4月18日"
            edited.save(path)
            self.assertEqual(
                {item["reason"] for item in inspect(previous, 3)["unverified"]}, {"source-changed"}
            )
            current = snapshot()
            result = inspect(current, 1)
            self.assertEqual([item["code"] for item in result["findings"]], ["EVT-07"])
            self.assertEqual([item["code"] for item in result["matches"]], ["EVT-08"])
            self.assertEqual(result["matches"][0]["actual"]["value"], "2027年4月10日")
            hit = result["findings"][0]
            self.assertEqual(hit["reference"]["value"], "2027年4月12日")
            self.assertEqual(hit["actual"]["value"], "2027年4月18日")
            self.assertEqual(
                hit["actual"]["location"], {"kind": "cell", "table": 1, "row": 2, "column": 3}
            )
            loc = hit["reference"]["location"]
            self.assertEqual((loc["startByte"], loc["endByte"]), (148, 164))
            with self.assertRaisesRegex(ContractError, "request-mismatch"):
                validate_current(current, first, engine_version=__version__, exit_code=0)
        self.assertEqual(fixture_path.read_bytes(), original)

    def test_workshop_locations_and_late_response(self):
        path = studio / "00_input" / "fixtures" / "workshop.json"
        original = path.read_bytes()
        fixture = json.loads(original)
        before, after, external = fixture["before"], fixture["expected"]["after"], fixture["external"]
        expected, edit = fixture["expected"], fixture["edit"]
        start = expected["prefixBytes"]
        end = start + expected["initialBytes"]
        data = before.encode()
        self.assertEqual(sha256(data).hexdigest(), expected["beforeSha256"])
        self.assertEqual(data[start:end], edit["initial"].encode())
        self.assertEqual(data[:start] + edit["replacement"].encode() + data[end:], after.encode())
        self.assertEqual(sha256(after.encode()).hexdigest(), expected["afterSha256"])

        # This is a literal rule over Markdown. It does not compare Word table cells.
        original_date = edit["initial"]
        for text, offsets in (
            (before, [(148, 164), (191, 207)]),
            (after, [(191, 207)]),
            (external, [(191, 207)]),
        ):
            result = self.run_proof(workshop_request(text, original_date), 1)
            locations = [hit["location"] for hit in result["findings"]]
            self.assertEqual([(loc["startByte"], loc["endByte"]) for loc in locations], offsets)
        forbidden = "2027年4月18日"
        old_req, new_req = (workshop_request(text, forbidden) for text in (after, external))
        old_result = self.run_proof(old_req, 0)
        new_result = self.run_proof(new_req, 1)
        self.assertEqual(
            [hit["location"] for hit in new_result["findings"]],
            [{"kind": "utf8-range", "startByte": start, "endByte": end}],
        )
        with self.assertRaisesRegex(ContractError, "request-mismatch"):
            validate_current(new_req, old_result, engine_version=__version__, exit_code=0)
        self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("studio", type=Path, help="vicugna-document-studio checkout")
    parser.add_argument("--proof", default="vicugna-proof", help="installed CLI path")
    args = parser.parse_args()
    studio, proof = args.studio.resolve(), args.proof
    unittest.main(argv=[__file__], verbosity=2)
