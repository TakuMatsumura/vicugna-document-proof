import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from vicugna_proof.contracts import (
    ContractError,
    digest,
    validate_request,
    validate_result,
    validate_schema,
)

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = ROOT / "00_input" / "contracts"
EXITS = {"clean": 0, "findings": 1, "failed": 2, "unavailable": 3, "unverified": 3}


def pair(name):
    return tuple(
        json.loads((ORIGINAL / "examples" / f"{name}.{part}.json").read_bytes())
        for part in ("request", "result")
    )


class ContractTests(unittest.TestCase):
    def test_frozen_schemas_match_input(self):
        for name in ("CheckRequest.schema.json", "CheckResult.schema.json"):
            with self.subTest(name=name):
                frozen = (ROOT / "vicugna_proof" / "schemas" / name).read_bytes()
                self.assertEqual(frozen, (ORIGINAL / name).read_bytes())
                Draft202012Validator.check_schema(json.loads(frozen))

    def test_examples_and_exit_codes(self):
        for name, expected in EXITS.items():
            with self.subTest(name=name):
                req, res = pair(name)
                validate_schema("CheckRequest", req)
                validate_schema("CheckResult", res)
                if name == "failed":
                    with self.assertRaisesRegex(ContractError, "^rules-digest-mismatch$"):
                        validate_request(req)
                else:
                    validate_request(req)
                self.assertEqual(validate_result(req, res), expected)

    def test_malformed_values_in_each_example(self):
        for name in EXITS:
            req, res = pair(name)
            for schema, obj in (("CheckRequest", req), ("CheckResult", res)):
                cases = {
                    "missing": {k: v for k, v in obj.items() if k != "requestId"},
                    "version": {**obj, "contractVersion": "1.0.1"},
                    "type": {**obj, "requestId": 42},
                    "extra": {**obj, "unknown": True},
                    "surrogate": {**obj, "requestId": "\ud800"},
                }
                for case, invalid in cases.items():
                    with (
                        self.subTest(name=name, schema=schema, case=case),
                        self.assertRaises(ContractError),
                    ):
                        validate_schema(schema, invalid)

    def test_mismatched_identity_or_count_in_each_example(self):
        for name in EXITS:
            req, res = pair(name)
            for field, value in (
                ("requestId", "another-request"),
                ("inputSetSha256", "0" * 64),
                ("rulesSha256", "1" * 64),
                ("checkedCount", res["checkedCount"] + 1),
            ):
                with self.subTest(name=name, field=field):
                    self.reject_result(req, {**res, field: value})

    def reject_result(self, req, res):
        # These cases must reach semantic validation.
        validate_schema("CheckResult", res)
        with self.assertRaises(ContractError):
            validate_result(req, res)

    def reject_request(self, req, error):
        validate_schema("CheckRequest", req)
        with self.assertRaisesRegex(ContractError, f"^{error}$"):
            validate_request(req)
        _, failed = pair("failed")
        for field in ("requestId", "inputSetSha256", "rulesSha256"):
            failed[field] = req[field]
        failed["error"] = error
        self.assertEqual(validate_result(req, failed), 2)
        self.reject_result(req, {**failed, "error": "engine-unavailable"})

    def test_hashes_are_recomputed(self):
        req, _ = pair("clean")
        self.reject_request({**req, "rulesSha256": "1" * 64}, "rules-digest-mismatch")
        self.reject_request({**req, "inputSetSha256": "2" * 64}, "input-set-digest-mismatch")
        req["inputs"][0]["text"] += "🎫"
        req["inputSetSha256"] = digest(req["inputs"])
        self.reject_request(req, "source-digest-mismatch")

    def test_reference_is_pinned_and_input_order_matters(self):
        req, _ = pair("unverified")
        req["inputs"].reverse()
        self.reject_request(req, "input-set-digest-mismatch")
        req["inputs"].reverse()
        req["inputs"][1]["sourceSha256"] = "0" * 64
        self.reject_request(req, "input-set-digest-mismatch")

    def test_ambiguous_binary_sources(self):
        for fmt in ("docx", "pdf"):
            with self.subTest(fmt=fmt):
                req, _ = pair("unverified")
                req["inputs"][1].update(format=fmt, text="not in the referenced file")
                req["inputSetSha256"] = digest(req["inputs"])
                self.reject_request(req, "ambiguous-input")

    def test_duplicate_ids(self):
        req, _ = pair("clean")
        req["inputs"] *= 2
        req["inputSetSha256"] = digest(req["inputs"])
        self.reject_request(req, "duplicate-document-id")
        req, _ = pair("clean")
        req["rules"] *= 2
        req["rulesSha256"] = digest(req["rules"])
        self.reject_request(req, "duplicate-rule-code")

    def test_inconsistent_status(self):
        for name, status in (
            ("clean", "findings"),
            ("findings", "clean"),
            ("unavailable", "unverified"),
            ("unverified", "findings"),
        ):
            with self.subTest(name=name, status=status):
                _, res = pair(name)
                with self.assertRaises(ContractError):
                    validate_schema("CheckResult", {**res, "status": status})

    def test_unavailable_is_not_an_invalid_request(self):
        req, res = pair("unavailable")
        self.reject_result(req, {**res, "error": "rules-digest-mismatch"})
        _, findings = pair("findings")
        self.reject_result(req, {**res, "findings": findings["findings"]})

    def test_bad_finding_references(self):
        for change in (
            {"documentId": "unknown"},
            {"documentId": "unavailable-02"},
            {"code": "unknown"},
        ):
            with self.subTest(change=change):
                req, res = pair("unverified")
                res["findings"][0].update(change)
                self.reject_result(req, res)

    def test_bad_unverified_references(self):
        req, res = pair("unverified")
        self.reject_result(req, {**res, "unverified": res["unverified"] * 2})
        res["unverified"][0]["documentId"] = "unknown"
        self.reject_result(req, res)

    def test_literal_location_and_format(self):
        for location in (
            {"kind": "utf8-range", "startByte": 12, "endByte": 12},
            {"kind": "utf8-range", "startByte": 12, "endByte": 100},
            {"kind": "utf8-range", "startByte": 13, "endByte": 28},
            {"kind": "utf8-range", "startByte": 12, "endByte": 27, "number": 1},
            {"kind": "page", "number": 1},
            {"kind": "file"},
        ):
            with self.subTest(location=location):
                req, res = pair("findings")
                res["findings"][0]["location"] = location
                self.reject_result(req, res)

    def test_count_is_document_rule_pairs(self):
        req, res = pair("unverified")
        req["rules"].append({"code": "TERM", "kind": "forbidden-literal", "literal": "任意"})
        req["rulesSha256"] = res["rulesSha256"] = digest(req["rules"])
        self.reject_result(req, res)
        res["checkedCount"] = 2
        self.assertEqual(validate_result(req, res), 3)

    def test_omitted_or_duplicated_hits(self):
        req, res = pair("findings")
        self.reject_result(req, {**res, "status": "clean", "findings": []})
        self.reject_result(req, {**res, "findings": res["findings"] * 2})
