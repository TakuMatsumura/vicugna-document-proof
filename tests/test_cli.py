"""Exercise the 1.0.0 protocol across a real process boundary (P02)."""

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

from vicugna_proof.contracts import digest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "00_input" / "fixtures"


def fixture(name):
    return json.loads((FIXTURES / name).read_bytes())


def request_for(source):
    inputs = [
        {
            "documentId": "draft",
            "format": "markdown",
            "text": source.decode("utf-8"),
            "sourceSha256": hashlib.sha256(source).hexdigest(),
        }
    ]
    kinds = {"unfilled": "missing-marker", "term": "forbidden-literal"}
    rules = [
        {"code": rule["id"], "kind": kinds[rule["id"]], "literal": rule["needle"]}
        for rule in fixture("criteria.json")["literalRules"]
    ]
    return {
        "contractVersion": "1.0.0",
        "requestId": "fixture",
        "inputs": inputs,
        "rules": rules,
        "inputSetSha256": digest(inputs),
        "rulesSha256": digest(rules),
    }


def encode(request):
    return json.dumps(request, ensure_ascii=False).encode("utf-8")


def run_cli(payload):
    return subprocess.run(
        [sys.executable, "-B", "-m", "vicugna_proof", "check", "--stdin"],
        input=payload,
        cwd=ROOT,
        capture_output=True,
        timeout=10,
        check=False,
    )


class ProofCLI(unittest.TestCase):
    def check_request(self, request, exit_code):
        process = run_cli(encode(request))
        self.assertEqual(process.returncode, exit_code, process.stderr)
        # A single JSON value on stdout, with no banner or trailing logs.
        result = json.loads(process.stdout.decode("utf-8"))
        for key in ("contractVersion", "requestId", "inputSetSha256", "rulesSha256"):
            self.assertEqual(result[key], request[key])
        return result

    def test_fixtures_keep_bytes_and_locations(self):
        for case in fixture("expected.json"):
            if case["stage"] != "P02":
                continue
            path = FIXTURES / case["file"]
            original = path.read_bytes()
            for newline in (b"\n", b"\r\n"):
                with self.subTest(case=case["case"], newline=newline):
                    raw = original.replace(b"\r\n", b"\n").replace(b"\n", newline)
                    request = request_for(raw)
                    result = self.check_request(request, case["expectedExit"])
                    self.assertEqual(result["status"], "findings" if case["hits"] else "clean")
                    self.assertEqual(result["checkedCount"], 2)
                    self.assertEqual(result["unverified"], [])
                    actual = []
                    for hit in result["findings"]:
                        self.assertEqual(hit["documentId"], "draft")
                        loc = hit["location"]
                        self.assertEqual(loc["kind"], "utf8-range")
                        start, end = loc["startByte"], loc["endByte"]
                        actual.append(
                            {
                                "id": hit["code"],
                                "line": raw[:start].count(b"\n") + 1,
                                "text": raw[start:end].decode("utf-8"),
                            }
                        )
                    self.assertCountEqual(actual, case["hits"])
                    self.assertEqual(self.check_request(request, case["expectedExit"]), result)
                    self.assertEqual(path.read_bytes(), original)

    def test_counts_one_check_per_rule_even_with_repeated_hits(self):
        raw = "\ufeff> 【要記入】\r\n`【要記入】` 【要記入】".encode()
        result = self.check_request(request_for(raw), 1)
        self.assertEqual(result["checkedCount"], 2)
        marker = "【要記入】".encode()
        locations = [item["location"] for item in result["findings"]]
        self.assertEqual(len(locations), 3)
        self.assertEqual(len({loc["startByte"] for loc in locations}), 3)
        for loc in locations:
            self.assertEqual(raw[loc["startByte"] : loc["endByte"]], marker)

    def test_unapproved_path_is_unverified_and_preserves_other_findings(self):
        path = FIXTURES / "review.md"
        original = path.read_bytes()
        request = request_for("【要記入】".encode())
        request["inputs"].append(
            {
                "documentId": "ref",
                "format": "markdown",
                "inputRef": str(path),
                "sourceSha256": hashlib.sha256(original).hexdigest(),
            }
        )
        request["inputSetSha256"] = digest(request["inputs"])
        result = self.check_request(request, 3)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["checkedCount"], 2)
        self.assertEqual([f["documentId"] for f in result["findings"]], ["draft"])
        self.assertEqual([u["documentId"] for u in result["unverified"]], ["ref"])
        self.assertEqual(path.read_bytes(), original)

    def test_invalid_wire_input(self):
        valid = encode(request_for(b"synthetic"))
        duplicate = b'{"requestId":"other",' + valid[1:]
        for payload in (b"{", valid + valid, valid.replace(b"synthetic", b"\xff"), duplicate):
            with self.subTest(prefix=payload[:24]):
                process = run_cli(payload)
                self.assertEqual(process.returncode, 2)
                self.assertEqual(process.stdout, b"")
                self.assertTrue(process.stderr.strip())

    def test_unknown_contract_version(self):
        request = request_for(b"synthetic")
        request["contractVersion"] = "99.0.0"
        self.assertEqual(run_cli(encode(request)).returncode, 2)

    def test_digest_mismatch(self):
        for field in ("sourceSha256", "inputSetSha256", "rulesSha256"):
            with self.subTest(field=field):
                request = request_for("【要記入】".encode())
                if field == "sourceSha256":
                    request["inputs"][0][field] = "0" * 64
                    request["inputSetSha256"] = digest(request["inputs"])
                else:
                    request[field] = "0" * 64
                result = self.check_request(request, 2)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["checkedCount"], 0)
                self.assertEqual(result["findings"], [])
