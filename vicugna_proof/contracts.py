"""Read-only validation of versioned CheckRequest and CheckResult pairs."""

import json
from hashlib import sha256
from pathlib import Path

from jsonschema import Draft202012Validator

from . import FIELD_VERSION, FIELD_VERSIONS, PUBLICATION_VERSION
from .fields import Document, normalize


class ContractError(ValueError):
    """Only short reason codes may cross the process boundary."""


MAX_CHECKS = 10_000
MAX_BYTES_SCANNED = 64 * 1024 * 1024
_SCHEMA_DIR = Path(__file__).with_name("schemas")
_VALIDATORS = {
    (version, name): Draft202012Validator(
        json.loads((_SCHEMA_DIR / f"{name}{suffix}.schema.json").read_text(encoding="utf-8"))
    )
    for version, suffix in (
        ("1.0.0", ""),
        (FIELD_VERSION, ".fields"),
        (PUBLICATION_VERSION, ".publication"),
    )
    for name in ("CheckRequest", "CheckResult")
}
_IDENTITY = ("contractVersion", "requestId", "inputSetSha256", "rulesSha256")
_INPUT_ERRORS = {
    "schema-invalid",
    "invalid-utf8",
    "ambiguous-input",
    "duplicate-document-id",
    "duplicate-rule-code",
    "source-digest-mismatch",
    "input-set-digest-mismatch",
    "rules-digest-mismatch",
    "invalid-reference",
    "invalid-expected",
    "unused-document",
    "invalid-selector",
}


def digest(value) -> str:
    """Hash the ordered array using the contract's canonical JSON encoding."""
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def validate_schema(name: str, obj: object) -> None:
    """Check structure only, even for the intentionally bad rules digest example."""
    version = obj.get("contractVersion") if isinstance(obj, dict) else None
    if not isinstance(version, str) or (version, name) not in _VALIDATORS:
        raise ContractError("schema-invalid")
    if not _VALIDATORS[version, name].is_valid(obj):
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

    if req["contractVersion"] in FIELD_VERSIONS:
        layouts = {}
        targets = set()
        used = set()
        for rule in req["rules"]:
            used.add(rule["documentId"])
            if "layout" in rule:
                if layouts.setdefault(rule["documentId"], rule["layout"]) != rule["layout"]:
                    raise ContractError("invalid-selector")
                key = (rule["documentId"], rule["label"])
                if key in targets or normalize("exact-text", rule["label"]) is None:
                    raise ContractError("invalid-selector")
                targets.add(key)
            if "referenceId" in rule:
                if rule["referenceId"] == rule["documentId"]:
                    raise ContractError("invalid-reference")
                used.add(rule["referenceId"])
            elif normalize(rule["type"], rule["expected"]) is None:
                raise ContractError("invalid-expected")
            if rule.get("rowKey", {}).get("label") == rule["label"]:
                raise ContractError("invalid-selector")
        ids = {doc["documentId"] for doc in req["inputs"]}
        if used - ids:
            raise ContractError("invalid-reference")
        if ids - used:
            raise ContractError("unused-document")


def validate_request(req: dict) -> None:
    """Check a request without resolving inputRef or reading source files."""
    validate_schema("CheckRequest", req)
    _request_semantics(req)


def occurrences(source, literal):
    """Byte offsets of all matches, including overlapping occurrences."""
    start = source.find(literal)
    while start >= 0:
        yield start
        start = source.find(literal, start + 1)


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


def _check_field_result(req, res):
    docs = {doc["documentId"]: doc for doc in req["inputs"]}
    inline = {
        key: Document.markdown(doc["text"].encode()) for key, doc in docs.items() if "text" in doc
    }
    pending = {rule["code"]: rule for rule in req["rules"]}
    if res["checkedCount"] != len(res["matches"]) + len(res["findings"]):
        raise ContractError("invalid-count")

    def verify_position(doc_id, candidate, rule):
        loc = candidate["location"]
        if any(type(v) is not int for k, v in loc.items() if k != "kind"):
            raise ContractError("invalid-location")
        kinds = {
            "docx": ("cell", "paragraph"),
            "html": ("cell", "paragraph"),
            "pdf": ("page",),
            "markdown": ("utf8-range",),
            "text": ("utf8-range",),
        }
        if loc["kind"] not in kinds[docs[doc_id]["format"]]:
            raise ContractError("invalid-location")
        if "layout" in rule and loc["kind"] == "page":
            if (
                loc["line"] < 3 or loc["number"] > 64
                or ("endPage" in loc and (loc["line"] != 3 or not loc["number"] < loc["endPage"] <= 64))
            ):
                raise ContractError("invalid-location")
        if "layout" in rule and docs[doc_id]["format"] in ("docx", "html"):
            if rule["layout"] == "table":
                if loc["kind"] != "cell" or loc["column"] != 2 or loc["table"] != 1:
                    raise ContractError("invalid-location")
            elif (
                loc["kind"] != "paragraph" or loc["number"] < 3
                or (docs[doc_id]["format"] == "html" and loc["number"] % 2 == 0)
            ):
                raise ContractError("invalid-location")
        if loc["kind"] == "utf8-range":
            raw = candidate["value"].encode()
            if loc["endByte"] - loc["startByte"] != len(raw):
                raise ContractError("invalid-range")
            if doc_id in inline:
                text = docs[doc_id]["text"].encode()
                if text[loc["startByte"] : loc["endByte"]] != raw:
                    raise ContractError("invalid-range")

    for group in ("matches", "findings", "unverified"):
        for item in res[group]:
            rule = pending.pop(item["code"], None)
            if rule is None or item["documentId"] != rule["documentId"]:
                raise ContractError("invalid-finding")
            target, reference = rule["documentId"], rule.get("referenceId")
            if group == "unverified":
                doc_id = target if item["side"] == "target" else reference
                if doc_id is None:
                    raise ContractError("invalid-unverified")
                for candidate in item["candidates"]:
                    verify_position(doc_id, candidate, rule)
                continue
            if ("reference" in item) != (reference is not None):
                raise ContractError("invalid-reference")
            verify_position(target, item["actual"], rule)
            if reference:
                verify_position(reference, item["reference"], rule)
            for doc_id, key in ((target, "actual"), (reference, "reference")):
                if doc_id in inline:
                    hits, error = inline[doc_id].select(rule)
                    if error or hits != [item[key]]:
                        raise ContractError("invalid-evidence")
            value = item["reference"]["value"] if reference else rule["expected"]
            a = normalize(rule["type"], item["actual"]["value"])
            b = normalize(rule["type"], value)
            if a is None or b is None or (a == b) != (group == "matches"):
                raise ContractError("invalid-comparison")
    if pending:
        raise ContractError("missing-result")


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
    if req["contractVersion"] in FIELD_VERSIONS:
        _check_field_result(req, res)
        return {"clean": 0, "findings": 1, "unverified": 3}[res["status"]]
    docs = {doc["documentId"]: doc for doc in req["inputs"]}
    rules = {rule["code"]: rule["literal"].encode() for rule in req["rules"]}
    # In 1.0.0 an unreadable document skips all its literal rules.
    skipped = {item["documentId"] for item in res["unverified"]}
    if not skipped <= docs.keys() or len(skipped) != len(res["unverified"]):
        raise ContractError("invalid-unverified")
    if res["checkedCount"] != (len(docs) - len(skipped)) * len(rules):
        raise ContractError("invalid-count")

    sources = {key: doc["text"].encode() for key, doc in docs.items() if "text" in doc}
    if (
        len(docs) * len(rules) > MAX_CHECKS
        or sum(map(len, sources.values())) * len(rules) > MAX_BYTES_SCANNED
    ):
        raise ContractError("scan-limit")
    positions = set()
    for item in res["findings"]:
        key, code = item["documentId"], item["code"]
        if key not in docs or key in skipped or code not in rules:
            raise ContractError("invalid-finding")
        _check_location(item["location"], docs[key]["format"], sources.get(key), rules[code])
        if key in sources:
            position = (key, code, item["location"]["startByte"])
            if position in positions:
                raise ContractError("duplicate-finding")
            positions.add(position)
    # A structurally valid clean result can still have omitted actual hits.
    for key, source in sources.items():
        if key in skipped:
            continue
        for code, needle in rules.items():
            for start in occurrences(source, needle):
                if (key, code, start) not in positions:
                    raise ContractError("missing-finding")
    return {"clean": 0, "findings": 1, "unverified": 3}[res["status"]]


def validate_current(request: dict, result: dict, *, engine_version: str, exit_code: int) -> None:
    """Validate against the caller's *current* snapshot, not the previously sent one."""
    expected = validate_result(request, result)
    if result["engineVersion"] != engine_version:
        raise ContractError("engine-mismatch")
    if type(exit_code) is not int or exit_code != expected:
        raise ContractError("exit-mismatch")
