"""The caller must pin the currently selected version, including every reference."""

from hashlib import sha256
import unittest

from tests.test_contracts import pair
from vicugna_proof.contracts import ContractError, digest, validate_current
from vicugna_proof.engine import check


class HostTests(unittest.TestCase):
    def test_current_identity_and_exit(self):
        req, res = pair("unverified")

        def accept(snapshot, engine=res["engineVersion"], code=3):
            validate_current(snapshot, res, engine_version=engine, exit_code=code)

        accept(req)
        for config in [{"engine": "new-engine"}, {"code": 0}, {"code": 1}, {"code": -1}]:
            with self.subTest(config=config), self.assertRaises(ContractError):
                accept(req, **config)
        for key in ("requestId", "source", "reference", "rule"):
            modified, _ = pair("unverified")
            if key == "requestId":
                modified[key] += "-new"
            elif key == "source":
                modified["inputs"][0] = pair("clean")[0]["inputs"][0]
            elif key == "reference":
                modified["inputs"][1]["sourceSha256"] = "0" * 64
            else:
                modified["rules"][0]["literal"] += "!"
            modified["inputSetSha256"] = digest(modified["inputs"])
            modified["rulesSha256"] = digest(modified["rules"])
            with self.subTest(key=key), self.assertRaises(ContractError):
                accept(modified)

    def test_invalid_engine_output_is_not_an_invalid_request(self):
        req, _ = pair("clean")
        result, code = check(req, engine=lambda request: {})
        self.assertEqual((code, result["status"], result["error"]),
                         (3, "failed", "invalid-engine-response"))

    def test_limit_stops_large_results(self):
        req, _ = pair("findings")
        req["inputs"][0]["documentId"] = "a" * 100_000
        req["inputs"][0]["text"] *= 50
        doc = req["inputs"][0]
        doc["sourceSha256"] = sha256(doc["text"].encode()).hexdigest()
        req["inputSetSha256"] = digest(req["inputs"])
        res, code = check(req)
        self.assertEqual((code, res["status"], res["error"]), (3, "failed", "response-limit"))
