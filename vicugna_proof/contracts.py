"""Read-only validation for CheckRequest and CheckResult 1.0.0."""

from hashlib import sha256
import json
from pathlib import Path

from jsonschema import Draft202012Validator


class ContractError(ValueError):
    """Only short reason codes may cross the process boundary."""


_SCHEMA_DIR = Path(__file__).with_name("schemas")
_VALIDATORS = {
    name: Draft202012Validator(
        json.loads((_SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
    )
    for name in ("CheckRequest", "CheckResult")
}
_IDENTITY = ("contractVersion", "requestId", "inputSetSha256", "rulesSha256")
_INPUT_ERRORS = {
    "schema-invalid", "invalid-utf8", "ambiguous-input", "duplicate-document-id",
    "duplicate-rule-code", "source-digest-mismatch", "input-set-digest-mismatch",
    "rules-digest-mismatch",
}


def digest(value) -> str:
    """Hash the ordered array using the contract's canonical JSON encoding."""
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def validate_schema(name: str, obj: object) -> None:
    """Check structure only, even for the intentionally bad rules digest example."""
    if name not in _VALIDATORS or not _VALIDATORS[name].is_valid(obj):
        raise ContractError("schema-invalid")
    # Python's JSON decoder accepts isolated escaped surrogate code points.
    try:
        json.dumps(obj, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        raise ContractError("invalid-utf8") from None


def _request_semantics(req: dict) -> None:
    if len({doc["documentId"] for doc in req["inputs"]}) != len(req["inputs"]):
        raise ContractError("duplicate-document-id")
    if len({rule["code"] for rule in req["rules"]}) != len(req["rules"]):
        raise ContractError("duplicate-rule-code")

    for doc in req["inputs"]:
        # The 1.0.0 inputRef branch also accepts inline text for PDF and DOCX.
        if "inputRef" in doc and "text" in doc:
            raise ContractError("ambiguous-input")
        if len(doc["sourceSha256"]) != 64:
            raise ContractError("source-digest-mismatch")
        if "text" in doc and sha256(doc["text"].encode()).hexdigest() != doc["sourceSha256"]:
            raise ContractError("source-digest-mismatch")
    if digest(req["inputs"]) != req["inputSetSha256"]:
        raise ContractError("input-set-digest-mismatch")
    if digest(req["rules"]) != req["rulesSha256"]:
        raise ContractError("rules-digest-mismatch")


def validate_request(req: dict) -> None:
    """Check a request without resolving inputRef or reading source files."""
    validate_schema("CheckRequest", req)
    _request_semantics(req)


def _check_location(loc: dict, fmt: str, source: bytes | None, literal: bytes) -> None:
    kind = loc["kind"]
    if kind == "utf8-range" and fmt in ("text", "markdown"):
        start, end = loc["startByte"], loc["endByte"]
        if "number" in loc or type(start) is not int or type(end) is not int:
            raise ContractError("invalid-location")
        if end - start != len(literal) or (source is not None and source[start:end] != literal):
            raise ContractError("invalid-range")
    elif (kind, fmt) in (("paragraph", "docx"), ("page", "pdf")):
        if set(loc) != {"kind", "number"} or type(loc["number"]) is not int:
            raise ContractError("invalid-location")
    elif loc != {"kind": "file"} or source is not None:
        raise ContractError("invalid-location")


def validate_result(req: dict, res: dict) -> int:
    """Validate the pair and return its expected process exit code."""
    validate_schema("CheckRequest", req)
    validate_schema("CheckResult", res)
    if any(req[key] != res[key] for key in _IDENTITY):
        raise ContractError("request-mismatch")
    if type(res["checkedCount"]) is not int:
        raise ContractError("invalid-count")

    if res["status"] == "failed":
        if res["checkedCount"] or res["findings"] or res["unverified"]:
            raise ContractError("inconsistent-failure")
        # A failed request and an unavailable engine have the same status.
        try:
            _request_semantics(req)
        except ContractError as exc:
            if res["error"] != str(exc):
                raise ContractError("error-mismatch") from None
            return 2
        if res["error"] in _INPUT_ERRORS:
            raise ContractError("error-mismatch")
        return 3

    _request_semantics(req)
    docs = {doc["documentId"]: doc for doc in req["inputs"]}
    rules = {rule["code"]: rule["literal"].encode() for rule in req["rules"]}
    # In 1.0.0 an unreadable document skips all its literal rules.
    skipped = {item["documentId"] for item in res["unverified"]}
    if not skipped <= docs.keys() or len(skipped) != len(res["unverified"]):
        raise ContractError("invalid-unverified")
    if res["checkedCount"] != (len(docs) - len(skipped)) * len(rules):
        raise ContractError("invalid-count")

    sources = {key: doc["text"].encode() for key, doc in docs.items() if "text" in doc}
    for item in res["findings"]:
        key, code = item["documentId"], item["code"]
        if key not in docs or key in skipped or code not in rules:
            raise ContractError("invalid-finding")
        _check_location(item["location"], docs[key]["format"], sources.get(key), rules[code])
    return {"clean": 0, "findings": 1, "unverified": 3}[res["status"]]


def validate_current(request: dict, result: dict, *, engine_version: str, exit_code: int) -> None:
    """Validate against the caller's *current* snapshot, not the previously sent one."""
    expected = validate_result(request, result)
    if result["engineVersion"] != engine_version:
        raise ContractError("engine-mismatch")
    if type(exit_code) is not int or exit_code != expected:
        raise ContractError("exit-mismatch")
